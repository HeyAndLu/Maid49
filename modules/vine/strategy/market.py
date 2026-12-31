"""红藤秘弈普通桌边服务。只使用本局秘密线索购买、换货，不访问行程奖励。"""
from modules.recovery import incidents, restart, retrying, clicks
from modules.vine import click_result, reading
from collections import Counter
from dataclasses import dataclass,field
import re
import unicodedata
import time

import cv2
import numpy as np

from modules.control.vision import vision, position
from modules.vine import geometry, shelf as layout
from modules.vine.geometry import inside
from . import bonus_rules, build, catalog, gambit_rules, growth, vine_ui, shop_budget, table_fields


# 同排货格数用于校验存档，换货确认后重新选择。
PER_VISIT=shop_budget.PER_SHELF
# 牌桌、店内共用的已核徽记行。未实测的新增行不补坐标或伪造图案。
BADGE_ROWS=(188,252,315,379,443,507)


def badge_offsets(used):
    """从本帧持有栏标题中心到各槽中心的相对距离。按实占数量排版，不能用容量当数量。"""
    # 牌桌和商店标题分别在约 143、233。商店六位满栏中心约为 278、332、386、440、494、548。
    # 出售后变 5/6，动画结束后五位才展开为约 278、342、405、469、533。
    if used==6:
        return tuple(45+54*i for i in range(used))
    return tuple(y-143 for y in BADGE_ROWS[:used])


def shop_slot(used,offset):
    """在相邻实测行的中线内归入唯一槽，明确压中两行之间时不猜测。"""
    rows=badge_offsets(used)
    if not rows:
        return None
    nearest=min(range(len(rows)),key=lambda i:abs(offset-rows[i]))
    gap=min((abs(v-rows[nearest]) for i,v in enumerate(rows) if i!=nearest),default=63)
    return nearest if 2*abs(offset-rows[nearest])<gap else None


# 从第一次回读算起，覆盖拉格升级动画、五轮公共补读和实际识图时间。
# 这是只读截止，不是固定等待；确认本格结清就立刻返回，不获取任何补点资格。
_RECEIPT_SECONDS=26.


class Mismatch(RuntimeError):
    """不能核准同一局时只放弃历史加成。与失焦、急停、弹窗分开处理。"""


class _Order(tuple):
    """兼容公共看护的四字段解包，在单次待发送请求上同时绑定实测位置。"""
    def __new__(cls,store,button,identity,*,note_block=None):
        order=super().__new__(cls,store)
        order.point=(button.x,button.y)
        order.identity=identity
        order.diagnostic=""
        order.note_block=note_block
        order.reviewed=None
        order.cursor=None
        return order


def same_store(frame,store,point=None):
    """临按复核格号及实际落点，货架移动后绝不沿用先前位置。"""
    from . import holdings
    if isinstance(store,holdings.Action):
        return holdings.verify(frame,store,point)
    if isinstance(store,_Order):
        store.reviewed=None
        store.cursor=None
        if point is not None and point!=store.point:
            if store.note_block:
                store.note_block("motion",frame,click=True,sent_count=0)
            return False
        point=store.point
    issues=[]
    try:
        matched=_store_evidence(frame,store,point=point,issues=issues) is True
    except Exception as exc:
        if isinstance(store,_Order) and store.note_block:
            store.note_block("exception",frame,exc,click=True)
        raise
    if not matched and isinstance(store,_Order):
        # 临按使用独立帧，先把本帧交看护。持键或提交期间由看护延迟到松键后报告。
        if store.note_block:
            store.note_block("motion",frame,click=True,sent_count=0,expected="牌局")
        view=vision.frame_page(frame)
        if view is not None:
            store.diagnostic=("、".join(issues)+" · " if issues else "")+_ticket_detail(view)
    return matched


def _ticket_detail(page):
    """仅提取与商店核价有关的文字和位置。账户、长数字和未知的画面正文不写入日志。"""
    tags=[]
    for t in page.labels:
        if "购买" not in t.text:
            continue
        # 只输出位置与分类，不把价签旁可能粘连的任意原文写入记录。
        tags.append(f"购买({t.x},{t.y}) {t.confidence:.2f}")
    marks=[s for s in ("桌边服务","下一回合","知情者","火漆印章","支付","补充","确认","兑换",
                       "使用道具","充值","行程不足","抽取","验证码","取消","登录") if page.has(s)]
    return "、".join(marks)+" · 价签 "+(" / ".join(tags[:5]) or "未读到")


def _store_evidence(frame,store,*,point=None,targets=None,identity=None,issues=None):
    """原格识别遗漏返回空，完整交易矛盾返回假。只有输入前的只读步骤可据此区分补读与停止。"""
    shelf,item,price,pictures=store
    page=vision.recognized(frame)
    if page.check_update().blocking_notice() or page.has("确认","取消","是否","行程不足","重新登录"):
        raise vision.ResourcePrompt("桌边服务出现其他操作或账号提示，未继续交易")
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return None
    content=vine_ui.stable_shop_content(page)
    if content is None:
        return None
    content.safe()
    # 卡片详情会吃掉第一下点击。选购和临按各自看当帧，不能把收起卡片当作下单。
    from . import holdings
    if holdings.panel_visible(page):
        if issues is not None:
            issues.append("持有卡详情尚未收起")
        return None
    identity=getattr(store,"identity",identity)
    if identity is not None and not _store_identity(page,*identity):
        return False
    # 仅复用当前同一帧的四个实测货位。临按另取的新图会从头定位，原货架不能给新帧授权。
    places=_grid(page,frame)
    now=read(page,frame,slots=(item.slot,) if item else (),issues=issues,places=places,
             backup=shelf.money if isinstance(store,_Order) else None)
    if not now:
        return None
    if (now.money,now.count,now.capacity)!=(shelf.money,shelf.count,shelf.capacity):
        return False
    # 仅同排更换，复用已核销的空格。购买和换货后的新货架一律从本帧重新取证。
    slots=(item.slot,) if item else range(4)
    pictures_now=_pictures(frame,page,places=places,cleared=_vacancies(pictures),slots=slots)
    missing=[str(k+1) for k in slots if pictures_now[k] is None or pictures[k] is None]
    if missing:
        if issues is not None:
            issues.append("缺货位 "+"/".join(missing))
        return None
    if not _same_pictures(pictures,pictures_now,item):
        if issues is not None:
            issues.append("原货架图案或售空状态有变化")
        return False
    if item:
        if item.is_knower and now.count>=now.capacity:
            return False
        if not now.listings or now.listings[0].source=="词条待核":
            return None
        if now.stock!=(item,):
            return False
    else:
        actual=change_price(page,frame,now.money,issues=issues)
        if actual is None or actual!=price:
            return None if actual is None else False
    button=layout.button(page,frame,item,places=places)
    if not button or point is not None and not (layout.at_purchase(button,point) if item else geometry.at_target(button,*point)):
        if issues is not None:
            issues.append("本格按钮或实际落点")
        return None
    if targets is not None:
        targets.append(button)
    if isinstance(store,_Order):
        # 只缓存通过原格、标价、余额和图案复核的本帧按钮内区，不缓存整个搜索框。
        store.reviewed=(frame,button.sample if item else button.bounds)
    return True


def _confirm_pair(ctx,verify_frame,reason,*,same=None):
    """在原前台按组重读，两帧须连续满足同一个只读条件。未核实则抛出 Mismatch，不重放输入。"""
    from . import table_fields
    game,epoch=ctx.game,ctx.focus_epoch
    def matches(frame):
        """仅原前台的同一店或同一手可以核实，临时漏字时整组作废。"""
        if not ctx.same_window_after_shift(game,epoch) or ctx.frame_epoch!=ctx.focus_epoch:
            raise Mismatch(reason)
        try:
            valid=verify_frame(frame)
        except table_fields.ConflictingTable as exc:
            incidents.signal(ctx,"unstable",frame=frame,error=exc,expected="牌局")
            valid=False
        except (table_fields.ChangingTable,vine_ui.Moving):
            valid=False
        return valid or None
    check=reading.Step(ctx)
    prior=False
    for second,frame in check.pairs():
        valid=matches(frame)
        if not valid:
            check.incomplete()
        if (second and valid and prior and (same(prior,valid) if same else valid==prior)
                and check.check()):
            return valid
        prior=valid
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
        if self.source=="词条待核" or "红价仅展示" in self.source:
            return None
        if self.name in build.KNOWERS or self.name in build.LAGER:
            return build.Offer(self.slot,self.name,self.price,self.trait)
        return None


@dataclass(frozen=True)
class Shelf:
    """本店线索、知情者和商品。observed 明确区分实读余额与当局收支补缺。"""
    money:int
    count:int
    stock:tuple[build.Offer,...]
    # 复核交易只比较钱包、持有数、目标货位和实际价。其余展示文字与 OCR 来源不影响交易一致性。
    listings:tuple[Listing,...]=field(default=(),compare=False)
    # 读取桌边现有分母，阿芙六个槽位，不能套用红蔷薇的五位。
    capacity:int=build.SLOTS
    observed:bool=field(default=True,compare=False)

    def skip_reason(self,state):
        """复用本帧已经读到的货架说明未选中原因，不为日志额外截屏或计算每件得分。"""
        if not self.listings:
            return "当前未读到剩余商品"
        if not self.stock:
            if any(item.source=="词条待核" for item in self.listings):
                return "商品词条未读清，其余已读商品不参与普通构筑"
            return "已识别商品均未适配普通构筑"
        affordable=[item for item in self.stock if item.price<=self.money]
        if not affordable:
            return f"现有 {self.money} 则，已识别可选商品最低 {min(x.price for x in self.stock)} 则"
        if all(item.is_knower for item in affordable):
            if self.count>=self.capacity:
                return f"知情者已满 {self.count}/{self.capacity}，没有可买的拉格"
            if all(item.name in build.order_names(state) for item in affordable):
                return "可买的知情者已经持有"
        return "现有组合下没有选中值得买入的商品"

    def summary(self):
        """只显示已核实的局内数值与商品名，供单帧只读检查和正常选购日志共用。"""
        goods="  ".join(f"{x.slot+1}·{x.trait}{x.name} {x.price}（{x.source}）" for x in self.listings)
        return (f"桌边服务 · 秘密线索 {self.money} 则 · 知情者 {self.count}/{self.capacity} · "
                +(goods or "没有核实到可辨认商品"))


def _complete_digits(frame,boxes,rows,value,required,minimum):
    """首读已有唯一数值但票数不足时，只补缺票的完整框。返回是否核齐、是否出现反例。"""
    if any(word!=value and re.fullmatch(r"0|[1-9][0-9]{0,2}",word)
           and q>=(.44 if len(word)==1 else .55) for word,q in rows):
        return False,True
    votes=sum(word==value and q>=minimum for word,q in rows)
    if not votes or len(rows)!=len(boxes):
        return False,False
    if votes>=required:
        return True,False
    for box,(word,q) in zip(boxes,rows):
        if word==value and q>=minimum or word and word!=value:
            continue
        # 不把预期值交给识别器，也不让同一框的两次推理各算一票。
        new,score=vision.ocr_review.reconsider(frame,box,(word,q),pattern=r"0|[1-9][0-9]{0,2}",minimum=.65)
        if not .65<=score<=1 or not re.fullmatch(r"0|[1-9][0-9]{0,2}",vision.decimal_text(new)):
            continue
        if vision.decimal_text(new)!=value:
            return False,True
        votes+=1
        if votes>=required:
            return True,False
    return False,False


def hand_money(page,frame):
    """牌桌余额独立定位。实测数字与同排票根互证，保存和接手都不按旧档金额选择候选。"""
    if frame is None or frame.shape!=(1080,1920,3):
        return None
    label=layout.value_label(page,frame,400,58)
    ticket=layout.wallet_offset(page,frame,center=(400,58),require_ticket=True)
    if ticket is None:
        return None
    # 票根决定整串数字取景。数字由一位变成三位时，实测字心还会额外横移。
    shift=ticket
    # 同排票根提供数字漏检时的位置。三位余额用更宽的裁切，不让窄框漏掉百位后仍得到两票。
    wide=not label or len(label.text)==3
    sizes=((24,14),(25,16),(27,18),(26,15)) if wide else ((19,14),(21,12),(23,16),(25,15))
    boxes=[position.shift((400-w,58-h,400+w,58+h),*shift) for w,h in sizes]
    boxes=[box for box in boxes if box]
    readings=layout.wallet_words(frame,400,58,shift,boxes)
    seen={s for s,q in readings if q>=.44 and any(c.isdigit() for c in s)}
    if len(seen)!=1:
        return None
    word=seen.pop()
    if not re.fullmatch(r"0|[1-9][0-9]{0,2}",word) or label and layout.balance_text(label.text)!=word:
        return None
    score,required=(.44,3) if len(word)==1 else (.65,2)
    if sum(q>=score and s==word for s,q in readings)>=required:
        return int(word)
    outline=layout._balance_bounds(frame,400,58,shift)
    crops=vision.digit_crops(frame,outline)
    if not crops:
        return None
    local=layout.number_rows(frame,crops)
    complete,_=_complete_digits(frame,crops,local,word,required,score)
    return int(word) if complete else None


# 整页漏字时仍交给 page.only 在同帧补读。去重的知情者最多各占一格、各扩一格。
_HOLDER_NAMES=frozenset(f"知情者{n}/{limit}"
                        for n in range(1+sum(it.family=="知情者" for it in catalog.ITEMS.values()))
                        for limit in range(max(n,min(build.BASE_CAPACITIES)),max(build.BASE_CAPACITIES)+n+1))


def _holder_text(text):
    return "".join(unicodedata.normalize("NFKC",text).split())


def _holder(page,box,count=None,*,positioned=False,receipt=False):
    """先核实本帧唯一完整的分数，角色与扩容来源由调用方再核。"""
    hits=[t for t in page.labels if inside(t,box) and _holder_text(t.text) in _HOLDER_NAMES]
    if len(hits)>1:
        return None
    labels=(hits[0].text,) if hits else _HOLDER_NAMES
    # 持有栏平时靠实测框、分数格式和角色容量互证。核销交易时仍按收据的数值门槛。
    if not receipt and hits and hits[0].bounds and vision.PAGE_SCORE<hits[0].confidence<=1:
        label=hits[0]
    else:
        label=geometry.one(page,labels,box) if positioned else page.only(labels,box)
    if not label:
        return None
    used,total=map(int,_holder_text(label.text)[3:].split("/"))
    if (used>total or count is not None and used!=count
            or not build.capacity_matches(total,0,0,unknown=used)):
        return None
    return label


def _receipt_counts(page,frame,holder):
    """同屏核算知情者数量。只补标题里的实占数和容量，不尝试从预期交易推算。"""
    if holder:
        return tuple(map(int,_holder_text(holder.text)[3:].split("/")))
    # 只在已定位的商店回执上使用。标题漏字时优先保留清楚的分数，完整读数冲突不能择一。
    seen=set()
    for label in page.labels:
        if not inside(label,(243,196,414,269)) or not label.bounds:
            continue
        match=re.fullmatch(r"(.{0,4}?)([0-9]{1,2}/[0-9]{1,2})",_holder_text(label.text))
        if match and label.confidence>vision.PAGE_SCORE and (not match[1] or match[1]=="知情者"
                or vision.page_word(match[1],label.confidence,("知情者",))):
            seen.add(match[2])
    if len(seen)>1:
        return None
    # 只取题头，整页和局部不得给出两个不同数字。位置偏移沿用公共局部定位。
    text=vision.local_value(frame,((270,212,383,252),(276,217,375,248),(273,214,379,250)),
                            r"(?:知情者)?[0-9]{1,2}[/／][0-9]{1,2}")
    if text:
        text=_holder_text(text).removeprefix("知情者")
        if seen and text not in seen:
            return None
    elif len(seen)==1:
        text=next(iter(seen))
    if text and "知情者"+text in _HOLDER_NAMES:
        used,total=map(int,text.split("/"))
        if used<=total and build.capacity_matches(total,0,0,unknown=used):
            return used,total
    return None


def hand_holder(page,count):
    """牌桌核对实占数量，分母与已核实的原局清单另行比较。"""
    return _holder(page,(243,109,414,176),count)


def badges(frame,count,*,holder=None):
    """将国服 1080p 牌桌从上到下的知情者徽记转为短的灰度差异指纹。只保存摘要，不保存图像。"""
    if (frame is None or frame.shape!=(1080,1920,3) or type(count) is not int
            or not 2<=count<=len(BADGE_ROWS)):
        return ()
    result=[]
    # 以本帧“知情者 n/m”定位整列，槽位数量及次序独立核对，不能根据已持有的名称调换位置。
    if holder is None:
        holder=hand_holder(geometry.sections(frame,((243,109,414,176),)),count)
    if not holder or not holder.bounds:
        return ()
    for offset in badge_offsets(count):
        x,y=holder.x+10,holder.y+offset
        section=geometry.crop(frame,(x-32,y-20,x+32,y+20),(0,0))
        if section is None:
            return ()
        tile=cv2.cvtColor(section,cv2.COLOR_BGR2GRAY)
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
    return bool(2<=len(expected)==len(actual)<=len(BADGE_ROWS) and len(set(expected))==len(expected)
                and len(set(actual))==len(actual)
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
        """原接口仍只接受完全相同的一手，不能凭相邻计数通过。"""
        return bool(self.evidence(frame,allow_advanced=False))

    def evidence(self,frame,*,allow_advanced,progress=None):
        """每帧独立核实原手或已推进的同局，返回供相邻帧比较的牌面和实读分母。"""
        from modules.vine import vine, table
        page=vision.scan(frame)
        # 用户重新接手时有可能已经来到下一家店。四格价签不是手牌，也不应让普通出牌误停。
        # 和主循环一样仅排除原位货架文字，发现其他收费或确认项仍然中止。
        if vine_ui.shop_heading(page):
            _check_resources(page)
            page=vine_ui.shop_labels(page,frame)
            content=vine_ui.stable_shop_content(page)
            if content is not None:
                content.safe()
            return False
        page=vine_ui.table_view(page)
        if page is None:
            return False
        page=table.counters(page,frame)
        count=sum(o.is_knower for o in self.items)
        holder=hand_holder(page,count)
        if not holder or not page.vine():
            return False
        limit=int(_holder_text(holder.text).split("/")[1])
        if not build.capacity_matches(limit,self.chapter,sum(o.expands for o in self.items)):
            return False
        turn=vine.status(page)
        if (progress and turn[0]!="/".join(map(str,progress))
                or not _store_identity(page,self.chapter,turn[0])):
            return False
        if turn!=self.turn and not (allow_advanced and self.badges and self._advanced(turn)):
            return False
        if turn[0]==self.turn[0] and hand_money(page,frame)!=self.money:
            return False
        if self.badges and not same_badges(self.badges,badges(frame,count,holder=holder)):
            return False
        cards=vine.hand(frame,pure=True) if self.chapter==6 else vine.hand(frame)
        vine._hand_count(page,cards)
        faces,raised=vine.signature(cards)
        if turn==self.turn and tuple(faces)!=self.cards:
            return False
        return turn,tuple(faces),frozenset(raised),limit

    def _advanced(self,turn):
        """只允许同轮相符的出弃次数变化，或相邻回合零分桌面。这个关系本身不足以认领原局。"""
        number,points,target,plays,drops=turn
        previous,score,goal,left,swaps=self.turn
        current,total=map(int,number.split("/"))
        last,size=map(int,previous.split("/"))
        if total!=size:
            return False
        if current==last+1:
            return points==0
        return current==last and target==goal and (
            plays==left-1 and drops==swaps and points>score
            or plays==left and drops==swaps-1 and points==score)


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
                or type(self.fees) is not int or (self.fees!=0 and self.fees<shop_budget.FIRST_PRICE)
                or self.fees<self.rolls*shop_budget.FIRST_PRICE+self.rolls*(self.rolls-1)//2):
            raise ValueError("货架更换费或次数不符")
        return self

    def for_restore(self,held):
        """旧档字段不可用时只放弃候选，交回原局按画面接手。"""
        try:
            return self.check(held)
        except ValueError as exc:
            raise Mismatch("旧构筑成长或换货费与持有不符") from exc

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


def money(page,frame,*,conflicts=None,review=True):
    """画面优先。只要读到矛盾的完整数字，就不能用收支备查来选边。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    def conflict():
        if conflicts is not None:
            conflicts.append("完整余额冲突")
        return None
    # 先按本帧票根及同排笔画分组，邻栏数字不否决余额，同栏冲突仍禁止沿用备查。
    labels=layout.wallet_labels(page,frame)
    if len(labels)>1:
        return conflict()
    label=labels[0] if labels else None
    offset=layout.wallet_offset(page,frame)
    if offset is None:
        return None
    # 提供足以覆盖三位数的完整区域。整页漏字或位数变化不再固定取两位数的中心。
    fields=[position.shift((364-w,65-h,364+w,65+h),*offset) for w,h in ((24,14),(25,16),(27,18),(26,15))]
    fields=[field for field in fields if field]
    rows=layout.wallet_words(frame,364,65,offset,fields)
    seen=[s for s,q in rows if re.fullmatch(r"0|[1-9][0-9]{0,2}",s) and q>=(.44 if len(s)==1 else .55)]
    actual=vision.decimal_text(label.text) if label else None
    if len(set(seen))>1 or actual and any(v!=actual for v in seen):
        return conflict()
    # 阿芙第二店实读 8，原框只有两次达到单字阈值。按完整笔画放大补读，不从收支倒推。
    if not seen or len(seen)<(3 if len(seen[0])==1 else 2):
        outline=layout._balance_bounds(frame,364,65,offset)
        more=layout.repeated_number(frame,vision.digit_crops(frame,outline)) if outline else None
        if more is not None:
            if actual and actual!=more or seen and seen[0]!=more:
                return conflict()
            return int(more)
    if not seen:
        # 整页有带边界的独立数字时，这个证据仍优先于从上一笔推算的金额。
        return int(actual) if actual and label.bounds and label.confidence>=.65 else None
    value=seen[0]
    if len(value)==1:
        verified=len(seen)>=3
    else:
        verified=sum(s==value and q>=.65 for s,q in rows)>=2
    if verified or actual==value and label.bounds and label.confidence>=.60:
        return int(value)
    # 原四框和三连读尚不足时，按同一实测票根重新取整串字形。补读只给首读已有的金额作证。
    if review and layout.wallet_offset(page,frame,require_ticket=True)==offset:
        outline=layout._balance_bounds(frame,364,65,offset)
        boxes=vision.digit_crops(frame,outline)
        if boxes:
            required,minimum=(3,.44) if len(value)==1 else (2,.65)
            complete,opposed=_complete_digits(frame,boxes,layout.number_rows(frame,boxes),value,required,minimum)
            if opposed:
                return conflict()
            if complete:
                return int(value)
    return None


def _direct_number(frame,x,y,*,gain=False,conflicts=None,review=False,candidates=None):
    """从当前实测票根或胜利合计旁取整栏，独立读价格或收入，不传递预期值。"""
    # 价签两侧是票根和竖线，需要容纳两位数。横幅合计的字号更大且与下一行分开。
    width,height=(29,19) if gain else (15,14)
    area=(x-width,y-height,x+width,y+height)
    if not (0<=area[0]<area[2]<=1920 and 0<=area[1]<area[3]<=1080):
        return None
    ink=vision.light_number_bounds(frame,area,floor=122 if gain else 132)
    fields=vision.digit_crops(frame,ink,margins=((5,5),(6,6),(7,7),(8,8)))
    if not fields:
        fields=tuple((area[0]+i,area[1]+j,area[2]-k,area[3]-j)
                     for i,j,k in ((0,0,0),(1,1,1),(2,0,0),(0,1,2)))
    # 判据是独立的完整读数。不会因为局内资金不足或恰好够买而倒推价格。
    rows=layout.number_rows(frame,fields)
    votes=[int(s) for s,q in rows if re.fullmatch(r"[1-9][0-9]{0,2}",s) and q>=(.44 if len(s)==1 else .55)]
    if candidates is not None:
        candidates.extend(votes)
    if len(set(votes))>1 and conflicts is not None:
        conflicts.append(_PRICE_CONFLICT)
    if len(votes)>=2 and len(set(votes))==1:
        return votes[0]
    if not gain and len(votes)<2:
        # 货格高亮时上下亮边会落入数字区。只用同一票根内的完整字框，保留异值否决。
        value=layout.repeated_number(frame,fields)
        if value is not None and int(value)>0:
            if all(n==int(value) for n in votes):
                return int(value)
            if conflicts is not None:
                conflicts.append(_PRICE_CONFLICT)
        elif review and ink and value is None and len(votes)==1 and conflicts is not None:
            # 只补已有整行报价的独立白字栏。更换、收入与出售不走此入口。
            word=str(votes[0])
            complete,opposed=_complete_digits(frame,fields,rows,word,2,.44 if len(word)==1 else .55)
            if opposed:
                conflicts.append(_PRICE_CONFLICT)
            elif complete:
                return votes[0]
    return None


def _won_income(page,frame):
    """只取本轮胜利横幅的「秘密线索获得」合计，不把下方的基础、次数和利息逐行重复记入。"""
    headers=[a for a in page.labels if "秘密线索" in a.text and "获得" in a.text
             and inside(a,(1260,411,1505,494))]
    if len(headers)!=1:
        return None
    title=headers[0]
    # 1080p 实机合计行文字中心约 (1377,459)，数字中心约 (1615,459)。
    # 先用本行已识别数字，漏字才在实际标题右侧重定位，绝不占用翻页的重试预算。
    left=title.bounds[2] if title.bounds else title.x+90
    height=max(15,(title.bounds[3]-title.bounds[1])//2) if title.bounds else 19
    def amounts(labels):
        return [a for a in labels if a.x>left and a.text.isdecimal()
                and inside(a,(1563,424,1668,493))
                and (abs(a.y-title.y)<=height or title.bounds and a.bounds
                     and a.bounds[1]<=title.y<a.bounds[3])]
    matches=amounts(page.labels)
    if not matches:
        matches=amounts(vision.measured_labels(frame,(1563,424,1668,493)))
    if len(matches)>1:
        return None
    if matches:
        mark=matches[0]
        word=vision.decimal_text(mark.text)
        if re.fullmatch(r"[1-9][0-9]{0,2}",word) and mark.confidence>=.60:
            return int(word)
    x,y=(matches[0].x,matches[0].y) if matches else (title.x+238,title.y)
    return _direct_number(frame,x,y,gain=True)


def _ticket(frame,dx,y,offset):
    """独立验证该货位付款图标与左上红色秘密线索票据形状相同，排除灰色和无纹理图案。"""
    def red(tile):
        """从局部图像提取红色相对蓝色的亮度，消除纯白价格文字。"""
        return cv2.subtract(tile[:,:,2],tile[:,:,0])
    # 教学实拍相关度约 0.94，102 个高亮像素及 0.86 相关度沿用已通过样例验收的约束。
    wallet=layout.coin(frame,offset)
    region=geometry.crop(frame,(805+dx,y-10,826+dx,y+10),(0,0))
    if region is None:
        return False
    tile=red(region)
    if wallet is None or min(wallet.std(),tile.std())<12 or np.count_nonzero(tile>27)<102:
        return False
    return cv2.matchTemplate(cv2.resize(wallet,(26,34)),cv2.resize(tile,(26,34)),cv2.TM_CCOEFF_NORMED)[0,0]>=.86


def _red_price(frame,x,y,*,conflicts=None):
    """仅用于余额不足时的红字标价展示。取实际票根旁整组字，重复读数，不从可用金额推测价格。"""
    # 第三店的 9 是深红底暗红字。白字框没有完整笔画，改读局部红、绿通道差。
    # 单价栏夹在票根与分隔线之间，边缘最多相差数像素，保留两位数完整笔画。
    # 7 和 9，原框左缘混入了票根右侧。按本格实际票根右缘至分隔线取景，
    # 用红色笔画定位整串数字，给识别器同时提供正常、反相、横排三份的局部文字。
    box=frame[y-15:y+15,x-9:x+17]
    if box.shape!=(30,26,3):
        return None
    red=cv2.subtract(box[:,:,2],cv2.max(box[:,:,0],box[:,:,1]))
    if red.max()<25:
        return None
    bright=cv2.normalize(red,None,0,255,cv2.NORM_MINMAX)
    _,mask=cv2.threshold(bright,0,255,cv2.THRESH_BINARY+cv2.THRESH_OTSU)
    left,top,w,h=cv2.boundingRect(mask)
    if h<6 or w<2:
        return None
    tiles=[]
    for source,pad in ((bright,3),(mask,5)):
        crop=source[top:top+h,left:left+w]
        tile=cv2.copyMakeBorder(crop,4,4,pad,pad,cv2.BORDER_CONSTANT,value=0)
        tile=cv2.cvtColor(tile,cv2.COLOR_GRAY2BGR)
        tiles.extend((tile,cv2.bitwise_not(tile),np.hstack([tile]*3)))
    reads,_=vision.reader().text_recognizer(tiles)
    votes={}
    for i,(raw,q) in enumerate(reads or ()):
        digits=layout.balance_text(raw)
        copies=3 if i%3==2 else 1
        if digits and q>=.55 and len(digits)%copies==0:
            part=digits[:len(digits)//copies]
            if re.fullmatch(r"[1-9][0-9]?",part) and digits==part*copies:
                votes.setdefault(int(part),set()).add(i//3)
    full=[n for n,groups in votes.items() if len(groups)==2]
    if len(full)==1:
        return full[0]
    if len(full)>1:
        if conflicts is not None:
            conflicts.append(_PRICE_CONFLICT)
        return None
    # 取悦等红字价格很暗，左侧票根的少量红边会扩大整框。
    # 再分离同一价签内有足够高度的字块，保留两位数。只用于展示超出余额的商品。
    stats=cv2.connectedComponentsWithStats(mask)[2][1:]
    strokes=[(a,b,a+c,b+d) for a,b,c,d,n in stats if 8<=d<=23 and 2<=c<=22 and n>=11
             and 1<=a and a+c<box.shape[1] and b>0 and b+d<box.shape[0]]
    if not 1<=len(strokes)<=2:
        return None
    l,t=min(s[0] for s in strokes),min(s[1] for s in strokes)
    r,b=max(s[2] for s in strokes),max(s[3] for s in strokes)
    if r-l>23 or abs((l+r)*.5-9)>7:
        return None
    tiles=[]
    for plane in (bright,mask):
        letter=cv2.resize(plane[t:b,l:r],None,fx=3,fy=3,interpolation=cv2.INTER_CUBIC)
        framed=cv2.copyMakeBorder(letter,9,9,10,10,cv2.BORDER_CONSTANT,value=0)
        glyph=cv2.cvtColor(framed,cv2.COLOR_GRAY2BGR)
        tiles.extend((glyph,cv2.bitwise_not(glyph),np.hstack((glyph,glyph,glyph))))
    rows,_=vision.reader().text_recognizer(tiles)
    extra={}
    for j,(raw,score) in enumerate(rows or ()):
        digits=layout.balance_text(raw)
        times=3 if j%3==2 else 1
        if not digits or score<.55 or len(digits)%times:
            continue
        part=digits[:len(digits)//times]
        if re.fullmatch(r"[1-9][0-9]?",part) and digits==part*times:
            extra.setdefault(int(part),set()).add(j//3)
    unique=[n for n,groups in extra.items() if len(groups)==2]
    if len(unique)>1:
        if conflicts is not None:
            conflicts.append(_PRICE_CONFLICT)
        return None
    return unique[0] if unique else None


def _red_review(frame,x,y,*,impossible=False):
    """票根和竖线中间暗红数字，原法缺读时再直接辨认彩色原图。仅供不可购买价签展示。"""
    fields=((x-12,y-14,x+15,y+14),(x-9,y-14,x+17,y+14))
    if not all(0<=l<r<=frame.shape[1] and 0<=t<b<=frame.shape[0] for l,t,r,b in fields):
        return None
    patch=frame[y-11:y+11,x-6:x+9]
    # 只有价签正中存在红字才补读。票根左侧自己也是红色，不能拿它当价格。
    if cv2.subtract(patch[:,:,2],cv2.max(patch[:,:,0],patch[:,:,1])).max()<25:
        return None
    if impossible:
        # 已完成独立首读，票根竖边被拼成超出合法价域的十位，保留原有暗红补读。
        values=[vision.ocr_review.reconsider(frame,box,("",0.),pattern=r"[1-9][0-9]?",minimum=.65)
                for box in fields]
    else:
        values=vision.words_at(frame,*fields,pattern=r"[1-9][0-9]?",minimum=.65)
    digits={vision.decimal_text(raw) for raw,_ in values}
    if len(digits)==1 and all(.65<=q<=1 for _,q in values) and re.fullmatch(r"[1-9][0-9]?",next(iter(digits))):
        return int(next(iter(digits)))
    return None


_PRICE_CONFLICT="价签与独立数字冲突"
_UNAFFORDABLE="余额低于当前更换价"


def _grid(page,frame):
    """普通局和教学共用一次带行列消歧的同帧定位，交易前另由 price 核验票根、数字和商品。"""
    return layout.grid(page,frame)


def price(page,frame,slot,*,balance=None,places=None,evidence=None):
    """货位先由本帧价签和列序确定，随后核实完整票根、单价和余额。"""
    if places is None:
        places=_grid(page,frame)
    if not places[slot]:
        return None
    dx,dy=places[slot]
    y=477+dy
    offset=layout.wallet_offset(page,frame)
    # 拼读之前保留原价签完整数字。一个清楚的反例就否决，不按期望单价挑证据。
    quoted=[]
    for t in page.labels:
        if abs(t.y-y)>25:
            continue
        text=unicodedata.normalize("NFKC",t.text)
        if 820+dx<=t.x<=854+dx and re.fullmatch(r"[0-9]+",text):
            quoted.append(layout.printed_price(frame,text,835+dx,y))
        elif abs(t.x-873-dx)<=75 and (m:=re.fullmatch(r"([0-9]{1,3})[一|I/丨.·◆◇]?购买",text)):
            quoted.append(layout.printed_price(frame,text,835+dx,y))
    if balance is None:
        balance=money(page,frame)
    if balance is None or not _ticket(frame,dx,y,offset):
        if evidence is not None:
            evidence.append("余额或票根")
        return None
    conflicts=[]
    review=evidence is not None and len(set(quoted))==1 and quoted[0] is not None
    candidates=[]
    direct=_direct_number(frame,835+dx,y,conflicts=conflicts,review=review,candidates=candidates)
    def mismatch(red=None):
        """只记价签区域的数字和位置。不重跑识字，不记录其他文字。"""
        if evidence is not None:
            def digits(values):
                return '/'.join(str(n) for n in values if type(n) is int and 0<=n<=999) or '缺'
            evidence.append(f"{_PRICE_CONFLICT} · 票根中心({835+dx},{y}) · 整行 {digits(quoted)}"
                            f" · 局部 {digits(candidates)} · 独立值 {digits((direct,))} · 红价 {digits((red,))}")
        return None
    # 末店实际暗红 9，旧数字栏混入票根竖边得到不存在的 19。只有全价未冲突、
    # 真实余量明确不够时才可补回展示。可购买、同一货币及临按仍由原票根流程判断。
    if direct is not None and direct>build.MAX_PRICE and not conflicts and not quoted and evidence is not None:
        dim=_red_review(frame,835+dx,y,impossible=True)
        if dim is not None and balance<dim<=build.MAX_PRICE:
            evidence.append("红价仅展示")
            return dim
    # 右上货格实际为 4｜购买，整行偶读 41。独立数字栏及两向拼读同时确认 4 才可
    # 分离末尾竖线。10、11 等合法两位价不裁末位，也不拿本局余额或图鉴单价推算。
    def consistent(whole,n):
        if whole==n:
            return True
        if whole is None or whole<=build.MAX_PRICE or direct!=n or not 1<=n<=9:
            return False
        # 第10回合：左边票券图标并入整行读成 67，独立数字四次均为 7。
        # 只让超出商品价域的相邻噪声进入下方同帧双向拼读，不能据尾数直接定价。
        # 还出现过 6｜购买 → 611。票根已定位，局部互相矛盾或整行是合法价都不归并。
        return (whole==10*n+1 and n>=2
                or (whole<100 and whole%10==n or n>=2 and whole==100*n+11)
                and len(candidates)>=2 and set(candidates)=={n})
    if (conflicts or direct is None and len(set(quoted))>1
            or direct is not None and (not 1<=direct<=build.MAX_PRICE
                                       or not all(consistent(value,direct) for value in quoted))):
        return mismatch()
    if direct is not None and all(value==direct for value in quoted):
        return direct
    dim=_red_price(frame,835+dx,y,conflicts=conflicts) if direct is None else None
    if conflicts:
        return mismatch(dim)
    # 一般货架可展示补读的暗红价。出售临按没有展示通道，不能拿补读价证明换入可行。
    reviewed=False
    if direct is None and dim is None and evidence is not None:
        dim=_red_review(frame,835+dx,y)
        reviewed=dim is not None
    if dim is not None and balance<dim<=build.MAX_PRICE:
        if any(value!=dim for value in quoted):
            return mismatch(dim)
        if evidence is not None:
            evidence.append("红价仅展示" if reviewed else "红价")
        return dim
    if evidence is not None:
        if direct is not None and any(value!=direct for value in quoted):
            mismatch()
        evidence.append("单价仍需与本格票根和钱包交叉核对")
    # 单独读价签没看清才尝试两种方向的原图拼读。不能用预算或图鉴价格代替实价。
    wallet=layout.wallet(frame,offset,balance)
    if wallet is None:
        return None
    # 第七店 10 则价格若只取 14 像素，会把 0 裁掉并高分误报 1。两个 28 像素宽框都覆盖两位数。
    tiles=[frame[y-14:y+14,x0+dx:x0+28+dx] for x0 in (822,821)]
    reads,_=vision.reader().text_recognizer([np.hstack(pair) for tile in tiles
                                             for pair in ((tile,wallet),(wallet,tile))])
    # 两种裁切，价格在前及余额在前各提供一份证据。允许其中一框漏字，
    # 但必须同时有两个方向的支持，完整反例和独立价签冲突均不得放行。
    if reads is None or len(reads)!=4:
        return None
    valid=[]
    for index,(raw,q) in enumerate(reads):
        word=unicodedata.normalize("NFKC","".join(raw.split()))
        if q>=.55 and word.isdecimal():
            valid.append((index%2,word,q))
    if len(valid)<2 or {i for i,_,_ in valid}!={0,1} or max(q for _,_,q in valid)<.62:
        return None
    matches=[n for n in range(1,build.MAX_PRICE+1)
             if all(consistent(value,n) for value in quoted)
             and all(word==(f"{n}{balance}",f"{balance}{n}")[direction] for direction,word,_ in valid)]
    return matches[0] if len(matches)==1 else None


def change_price(page,frame,balance,*,receipt=False,issues=None,visible=None):
    """读普通桌边更换价。校验左下角票据、文字、完整数字及实读余额，无法交叉核对返回空。"""
    def miss(reason):
        """记录未读清的区域供本局重读，故障报告只写固定短语，不写画面原文。"""
        if issues is not None:
            issues.append(reason)
        return None

    _check_resources(page)
    if frame is None or frame.shape[:2]!=(1080,1920) or type(balance) is not int or not 0<=balance<=999:
        return miss("商店画面或余额")
    # 选货和发后回读都可能仍持有原始 Page。复用这一帧的商店补读，不要求整页先读到导航。
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return miss("商店导航尚未稳定")
    if (not page.only(("桌边服务",),(435,206,590,287))
            or not geometry.one(page,("下一回合",),table_fields.NEXT_ROUND)
            # 店内下一回合始终存在，整图常漏掉左下的更换文字。只排除额外的同名选项，按钮单读。
            or any("更换" in t.text and not (t.text=="更换" and inside(t,(715,943,784,992)))
                   and not _change_description(page,t) for t in page.labels)
            or page.has("教学","免费","现在让我们","点击","更换确认")
            or any(t.text in ("出售","卖出") and t.bounds for t in page.labels)):
        return miss("商店标题或按钮")
    # 1080p 第十一店实图：票据中心 (599,967)，与钱包票据归一化相关度 0.877。
    # 红蓝差滤去价签白字；拒绝灰态、空白以及其他货币，绝不靠坐标点击。
    button=layout.change(page,frame)
    offset=layout.wallet_offset(page,frame)
    original=layout.coin(frame,offset)
    if not button or not button.bounds or original is None or original.std()<12:
        return miss("更换定位不唯一")
    # 文字偏一列就会把实拍票根相关度从 .935 降到 .733。独立定位图案，再按同行关系归属。
    # 左下票根约 28×28，实机同帧匹配约 .908。数字随票根走，按钮依旧认自己的实测文字。
    hit=position.find_template(layout.red(frame),(585,953,613,981),cv2.resize(original,(28,28)),min_score=.78)
    if not hit:
        return miss("更换票据图案")
    cx,cy,_=hit
    price_shift=cx-599,cy-967
    if not (button.bounds and cx<button.bounds[0] and button.bounds[1]-14<=cy<=button.bounds[3]+14):
        return miss("更换票根和按钮不在同一行")
    tile=geometry.crop(frame,(585,953,613,981),price_shift)
    if tile is None:
        return miss("更换票据不完整")
    badge=layout.red(tile)
    if badge.std()<12 or np.count_nonzero(badge>27)<230:
        return miss("更换票据图案")
    # 更换是付费动作。按实测字框佐证低分按钮，不再按旧中心重新限制位移。
    if button.confidence<.65:
        boxes=vision.digit_crops(frame,button.bounds,margins=((3,3),(5,4)))
        if not boxes or not any(t.strip()=="更换" and q>=.60 for t,q in vision.words_at(frame,*boxes)):
            return miss("更换按钮文字")
    conflicts=[]
    direct_price=_direct_number(frame,cx+26,cy+1,conflicts=conflicts)
    high=shop_budget.FIRST_PRICE+shop_budget.MAX_CHANGES+int(receipt)
    dx,dy=price_shift
    adjacent={int(t.text) for t in page.labels if 610<=t.x-dx<=641 and abs(t.y-967-dy)<16 and t.text.isdecimal()}
    if visible is not None:
        visible.update(adjacent)
    if conflicts or len(adjacent)>1:
        return miss(_PRICE_CONFLICT)
    if direct_price is not None:
        if not shop_budget.FIRST_PRICE<=direct_price<high or adjacent and direct_price not in adjacent:
            return miss(_PRICE_CONFLICT)
        if not receipt and direct_price>balance:
            return miss(_UNAFFORDABLE)
        return direct_price
    # 单独的 4 只读到 0.50。用两组完整价签与钱包正反拼读，允许拼接缝恰好出现一点，
    # 不删除数字中的标点，不按程序里的预期价格猜测。两个框均覆盖整段数字和右分割线。
    wallet=layout.wallet(frame,offset,balance)
    tags=[geometry.crop(frame,box,price_shift) for box in ((612,954,638,982),(613,953,637,981))]
    if wallet is None or any(tag is None for tag in tags):
        return miss("更换价签不完整")
    readings,_=vision.reader().text_recognizer([np.hstack(pair) for tag in tags
                                                for pair in ((tag,wallet),(wallet,tag))])
    # 扫光可能盖住一处边缘。每个方向只要有一次清晰的“余额与费用”组合，且其余清晰读数不冲突即可。
    if readings is None or len(readings)!=4 or max(q for _,q in readings)<.62:
        return miss("更换数字清晰度")
    useful=[(i,unicodedata.normalize("NFKC",word).replace(" ","")) for i,(word,q) in enumerate(readings) if q>=.55]
    # 只把能完整拆分出本帧已核实余额的拼读算作价格证据。局部漏笔不等于另一个报价。
    # 最后一笔后可能显示两位数上限，只作为回执。直接读出的不同数字始终否决。
    supported={}
    choices=range(shop_budget.FIRST_PRICE,shop_budget.FIRST_PRICE+shop_budget.MAX_CHANGES+int(receipt))
    for cost in choices:
        pairs=((cost,balance),(balance,cost))*2
        directions={i%2 for i,word in useful for a,b in (pairs[i],) if word in (f"{a}{b}",f"{a}.{b}")}
        if directions:
            supported[cost]=directions
    if visible is not None:
        visible.update(supported)
    if len(supported)!=1:
        return miss(_PRICE_CONFLICT if supported else "未拆出唯一的更换价和本店余额")
    cost,directions=next(iter(supported.items()))
    if adjacent and cost not in adjacent:
        return miss(_PRICE_CONFLICT)
    if len(directions)<2:
        # 一个方向未识别时，由同格完整价格的两种裁幅补证。不能单凭预期递增价换货。
        direct=vision.words_at(frame,*((cx+26-w,cy+1-h,cx+26+w,cy+1+h)
                                       for w,h in ((13,14),(12,14),(14,15),(13,16))))
        values=[int(word) for raw,q in direct if (word:=unicodedata.normalize("NFKC",raw)).isdecimal()
                and q>=(.44 if len(word)==1 else .56)]
        if len(values)<2 or set(values)!={cost}:
            return miss(_PRICE_CONFLICT if any(n!=cost for n in values) else "更换价缺少反向拼读或独立数字证据")
    if not receipt and cost>balance:
        return miss(_UNAFFORDABLE)
    return cost


def _change_description(page,line):
    """好事之徒的效果会提到更换商品。只排除标题下方同卡的完整说明，独立操作仍须查验。"""
    if (not line.bounds or not vision.PAGE_SCORE<line.confidence<=1
            or not re.search(r"每(?:次|当).{0,5}更换.{0,4}商品|更换.{0,4}商品(?:时|后)",line.text)):
        return False
    titles=[t for t in page.labels if t.text==bonus_rules.SHOP and t.bounds
            and vision.PAGE_SCORE<t.confidence<=1 and 20<=line.y-t.y<=141
            and t.bounds[0]-20<=line.x<=t.bounds[0]+370]
    return len(titles)==1 and any(inside(titles[0],(575+x,276+y,749+x,343+y))
                                  for x in (0,540) for y in (0,222))


_VACANT=object()


def _vacancies(pictures):
    """仅表示这一排已确认的空位。不能跨店、跨刷新或用于确认任何新购买。"""
    return tuple(i for i,old in enumerate(pictures) if old is _VACANT)


def _pictures(frame,page,*,places=None,cleared=(),slots=None):
    """按原格号保留四个位置。未请求的格为 None，绝不当成售空，也不能给整排换货作证。"""
    places=_grid(page,frame) if places is None else places
    def picture(slot,place):
        if slot in cleared:
            # 第十店 2、3 同时售空。只在原商店原排、已结清和本格没有新商品证据时
            # 延续空位，避免把透过空格看到的袖子当成换货。其余商品仍要独立核对。
            sx,sy=layout.nominal(slot)
            offsets=[(a[0]-layout.nominal(i)[0],a[1]-layout.nominal(i)[1])
                     for i,a in enumerate(places) if a is not None]
            if offsets:
                # 缺格时核对本帧所有相邻锚点，不凭第一个偏移忽略另一列的新商品。
                locations=(place,) if place is not None else tuple((sx+x,sy+y) for x,y in set(offsets))
                if not any(("购买" in t.text and abs(t.x-873-dx)<=75 and abs(t.y-477-dy)<=25)
                           or (575<=t.x-dx<=749 and 276<=t.y-dy<=343 and catalog.lookup(t.text))
                           for dx,dy in locations for t in page.labels):
                    return _VACANT
        if place is None:
            return None
        if _empty_slot(page,frame,slot,places=places):
            return _VACANT
        dx,dy=place
        region=geometry.crop(frame,(464+dx,302+dy,572+dx,459+dy),(0,0))
        if region is None:
            return None
        tile=cv2.resize(region,(23,32),interpolation=cv2.INTER_AREA)
        # 过渡空白不能证明原商品相同，也不能反过来证明换货成功。
        return tile if cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY).std()>=12 else None
    return tuple(picture(i,place) if slots is None or i in slots else None for i,place in enumerate(places))


def _same_pictures(first,second,item=None,*,sold=None):
    """购买只比对已核价的原格。更换涉及整屏，四格都要核对。亮度扫光可由图案结构互证。"""
    if len(first)!=4 or len(second)!=4:
        return False
    for slot in ((item.slot,) if item is not None else range(4)):
        if slot==sold:
            # 仅真实失焦后的已发购买回执允许跳过发生变化的原格。该格必须另证已空。
            continue
        before,now=first[slot],second[slot]
        if before is None or now is None:
            return False
        if before is _VACANT or now is _VACANT:
            if before is not now:
                return False
            continue
        if cv2.absdiff(before,now).mean()<=18:
            continue
        # 与原票据相同的归一化相关度方法。仅对有细节的局部图案开放，不能凭颜色或空白块认货。
        a=cv2.cvtColor(before,cv2.COLOR_BGR2GRAY)
        b=cv2.cvtColor(now,cv2.COLOR_BGR2GRAY)
        if min(a.std(),b.std())<12:
            return False
        # 108×157 缩至 23×32，边缘一格约为原图 5 像素。保留中间图案的同格强相关。
        core=a[1:-1,1:-1]
        if core.std()<3 or cv2.matchTemplate(b,core,cv2.TM_CCOEFF_NORMED).max()<.90:
            return False
    return True


def _shop_marks(page,frame,empty,count,*,places=None):
    """本店已成交后按槽位保存图案摘要。空位只标记索引，恢复时仍须实读该格已空。"""
    def mark(tile):
        if tile is None or tile is _VACANT:
            return None
        gray=cv2.cvtColor(tile,cv2.COLOR_BGR2GRAY)
        if gray.std()<12:
            return None
        small=cv2.resize(gray,(17,8),interpolation=cv2.INTER_AREA)
        bits=np.packbits(small[:,1:]>small[:,:-1]).tobytes().hex()
        return bits if 20<=int(bits,16).bit_count()<=108 else None

    if count>len(BADGE_ROWS):
        return ()
    pictures=_pictures(frame,page,places=places,slots=set(range(PER_VISIT))-set(empty))
    stamps=["" if i in empty else mark(tile) for i,tile in enumerate(pictures)]
    # 以本次实测持有数为锚。与牌桌指纹统一用标题到各个槽的距离。
    if count:
        holder=_holder(page,(243,196,414,269),count,positioned=True)
        if not holder or not holder.bounds:
            return ()
        for offset in badge_offsets(count):
            x,y=holder.x+10,holder.y+offset
            tile=geometry.crop(frame,(x-32,y-20,x+32,y+20),(0,0))
            stamps.append(mark(tile))
    if any(s is None for s in stamps) or len({s for s in stamps if s})<2:
        return ()
    return tuple(stamps)


def _matching_marks(saved,actual):
    """只按相同格号比较 128 位图案，沿用持有栏八位亮度容差，不能互换同价商品。"""
    return bool(saved and len(saved)==len(actual) and all(
        (not a and not b) or a and b and (int(a,16)^int(b,16)).bit_count()<=8
        for a,b in zip(saved,actual)))


def _store_identity(page,chapter,turn):
    """角色或回合有明示时只能否决不符记录。无明示时也不能省略实测货架与刷新价。"""
    if page.blocking_notice():
        return False
    rounds={m[1] for t in page.labels
            if (m:=re.fullmatch(r"回合:?([0-9]{1,2}/[0-9]{1,2})",table_fields.clean(t)))}
    roles={number for number,deck in gambit_rules.DECKS.items()
           if any(t.text==deck.role and vision.PAGE_SCORE<t.confidence<=1 for t in page.labels)}
    # 直接从桌边接手时可能没有角色或回合标题。已知的信息必须相符，未知信息不代填。
    return (len(rounds)<=1 and len(roles)<=1 and (not rounds or not turn or rounds=={turn})
            and (not roles or not chapter or roles=={chapter}))


def _shop_round(ctx,state):
    """绑定本次控制器与实读局面。直接接手允许角色或轮次暂缺，不据此推算上轮余额。"""
    turn=state.get("round") or ""
    chapter=state.get("chapter") or 0
    if (turn!=ctx.vine_round or chapter!=ctx.vine_chapter_id
            or (not turn or not chapter) and not state.get("live_shop")):
        return None
    return chapter,turn


def exact_name(frame,label,dx,dy):
    """按整页识别出的名字和位置再做一次独立小框核对，剔除邻居道具和持有栏同名。"""
    # 根据标题中文字数量预留每字约 20 像素。上、下行分别在 y=310 和 532 附近。
    if not (575<=label.x-dx<=749 and 276<=label.y-dy<=343):
        return False
    # 优先用实际标题边界，留白只影响取景，不要求两张框逐字一致。
    if label.bounds:
        boxes=vision.digit_crops(frame,label.bounds,margins=((1,1),(2,2),(4,4),(5,5),(6,6),(8,8)))
        words={word for word,q in vision.words_at(frame,*boxes) if vision.PAGE_SCORE<q<=1}
        return words=={label.text}
    # 图鉴候选无独立标题框时沿用两种裁幅，必须同名且不接纳近形文字。
    half=10*len(label.text)+6
    boxes=((label.x-w,label.y-h,label.x+w,label.y+h) for w,h in ((half,15),(half+3,17)))
    words=vision.words_at(frame,*boxes)
    return len(words)==2 and all(word==label.text and vision.PAGE_SCORE<q<=1 for word,q in words)


def _trait(page,dx,dy,*,notes=None):
    """区分得分、扩容与宿命。宿命影响出售与摧毁，在货格来源单列。"""
    tags=set()
    expansion=set()
    for text in page.labels:
        # 只看本帧同一货格的整块说明。换行、字体或悬停改变行距时不再卡三行旧中心。
        if not (585<=text.x-dx<=968 and 330<=text.y-dy<451):
            continue
        value="".join(unicodedata.normalize("NFKC",text.text).split())
        # 偏爱之冠、血蔷之冠只有宿命，笼络同时有狡猾和宿命。逐条拆开，
        # 不把“不能卖”视为情绪，也不取消同格已经核实的加成。成交后仍须保留本卡宿命禁售标记。
        rest=re.sub(r"(?:宿命)?:?无法卖出或摧毁","",value)
        if rest!=value or value.startswith("宿命:"):
            if notes is not None:
                notes.add("宿命")
            if rest==value and not any(t and t in value for t in build.TRAITS):
                continue
            value=rest
            if not value:
                continue
        # 狂热与愉悦同价。接受一整行或同一格分开的词条、效果，不能凭 5 则差价猜标签。
        if build.EXPAND in value or "知情者上限" in value:
            if not vision.PAGE_SCORE<text.confidence<=1:
                return None
            if value in ("狂热:知情者上限+1","狂热知情者上限+1"):
                expansion.update(("狂热","知情者上限+1"))
            elif value in ("狂热","狂热:","知情者上限+1",":知情者上限+1"):
                expansion.add(value.strip(":"))
            else:
                return None
            continue
        # 中文识别会把“狡猾”的猾认作猬，只对实机完整的“可信度+10”效果进行纠正。
        if value=="狡猬:可信度+10":
            value="狡猾:可信度+10"
        # 火漆印章的括号注释也有冒号，不属于知情者情绪。
        if value.startswith(("(","（")):
            continue
        if ":" not in value and value not in build.TRAITS and not value.startswith(("愉悦","狡猾","恐惧")):
            continue
        prefix=value.split(":")[0]
        if not prefix or prefix not in build.TRAITS or not vision.PAGE_SCORE<text.confidence<=1:
            return None
        tags.add(prefix)
    if expansion:
        if expansion!={"狂热","知情者上限+1"}:
            return None
        tags.add(build.EXPAND)
    return "" if not tags else next(iter(tags)) if len(tags)==1 else None


def local_title(frame,dx,dy,*,conflicts=None):
    """整页漏检或出现低分短标题时，用实机左对齐的原位置补读，至少两框同名才返回候选。"""
    if frame is None or frame.shape[:2]!=(1080,1920):
        return None
    # 两字印章在整页最容易丢失。短框和长框分别覆盖 2 至 6 字，不包含右侧的等级。
    measures=((599,57,19),(599,65,21),(602,65,15),(604,83,17),(602,95,15),(604,117,15))
    boxes=[(x+dx,310+dy-h,x+dx+w,310+dy+h) for x,w,h in measures]
    boxes=[box for box in boxes if position.shift(box,0,0)]
    if len(boxes)<2:
        return None
    tiles=[frame[t:b,l:r] for l,t,r,b in boxes]
    if max(tile.std() for tile in tiles)<10:
        return None
    results,_=vision.reader().text_recognizer(tiles)
    if results is None or len(results)!=len(boxes):
        return None
    words=[(t.strip(),float(q)) for t,q in results]
    known={item.name for t,q in words if q>=.50 and (item:=catalog.lookup(t))}
    if len(known)<=1 and not any(sum(t==name and q>=.50 for t,q in words)>=2 for name in known):
        # 只对有近形图鉴词的疑难标题补两框。候选名不能由所需的商品或价格反推。
        checked=0
        for i,(text,q) in enumerate(words):
            if ((q>=.50 and catalog.lookup(text)) or not re.fullmatch(r"[一-鿿]{2,6}",text)
                    or not catalog._near_titles(text)):
                continue
            if any(token in text for token in ("购买","支付","确认","出售","领取","兑换","登录","取消")):
                continue
            words[i]=vision.ocr_review.reconsider(frame,boxes[i],(text,q),names=catalog.ITEMS,
                                                  minimum=float(np.nextafter(vision.PAGE_SCORE,1.)))
            checked+=1
            if checked==2:
                break
        known={item.name for t,q in words if q>=.50 and (item:=catalog.lookup(t))}
    if len(known)>1:
        if conflicts is not None:
            conflicts.append("局部名称冲突")
        return None
    words=[(t,q) for t,q in words if q>=.50 and re.fullmatch(r"[一-鿿]{2,6}",t)]
    counts=Counter(t for t,_ in words)
    options=sorted(((bool(catalog.lookup(t)),count,t) for t,count in counts.items() if count>=2),reverse=True)
    if not options or len(options)>1 and options[0][:2]==options[1][:2]:
        return None
    word=options[0][2]
    if known and not catalog.lookup(word):
        return None
    # 低分读数只供字形匹配，还要核对图鉴的同格效果、局内币种和标价。
    return vision.Label(word,606+10*len(word)+dx,310+dy,max(q for t,q in words if t==word),
                        sample=(599+dx,289+dy,721+dx,331+dy))


def _item(page,frame,i,balance,places,*,issues=None):
    """同一张实测货位内复核名称、稀有度、词条和实际价，模糊时只舍弃该格。"""
    def miss(reason):
        if issues is not None:
            issues.append(f"第{i+1}格"+reason)
        return None
    if not places[i]:
        return miss("票根或行列")
    dx,dy=places[i]
    # 标题在左上，稀有度在右上。独立读出说明行，排除同店其他商品和持有栏的同名文字。
    titles=[t for t in page.labels if 575<=t.x-dx<=749 and 276<=t.y-dy<=343
            and t.confidence>=.48 and 2<=len(t.text)<=7
            and (t.y-dy<=330 or catalog.lookup(t.text))]
    known=[t for t in titles if catalog.lookup(t.text)]
    if len(known)==1:
        titles=known
    if any(t.text=="暂无道具" and abs(t.x-695-dx)<40 and abs(t.y-454-dy)<28 for t in page.labels):
        return None
    if len(known)>1:
        return miss("名称冲突")
    body=" ".join(t.text for t in page.labels if 585<=t.x-dx<=968 and 330<=t.y-dy<451
                  and t not in titles and t.confidence>=.55)
    # 右上格多次未列出。完整标题缺字时优先用同一票根定位的局部两种裁切，
    # 已有明确名称不覆盖。词条、图标、稀有度和本格价格仍分别核对。
    conflicts=[]
    local=local_title(frame,dx,dy,conflicts=conflicts) if not known else None
    if conflicts:
        return miss(conflicts[0])
    label=local if local and catalog.lookup(local.text) else titles[0] if len(titles)==1 else local
    if label is None:
        return miss("标题")
    entry=catalog.lookup(label.text)
    buttons=[t for t in page.labels if abs(t.x-873-dx)<=75 and abs(t.y-477-dy)<=25
             and re.fullmatch(r"(?:[0-9]{1,3}[一|I/]?)?购买",t.text)]
    # 购买文字可能被游戏的黑色指针遮住，只用它排除歧义。
    # 有本格票根与实际单价即可定位。其它操作和同格出现两个不同按钮仍属冲突。
    if len(buttons)>1 or any(t.text in ("出售","锁定","已售罄","确定","使用","暂无道具")
                              and abs(t.x-873-dx)<=79 and abs(t.y-477-dy)<=25 for t in page.labels):
        return miss("动作或售空标志")
    name=entry.name if entry else "标题待核"
    notes=set()
    tag=_trait(page,dx,dy,notes=notes)
    if tag is None:
        return miss(f"{name}的情绪行")
    evidence=[]
    value=price(page,frame,i,balance=balance,places=places,evidence=evidence)
    if value is None:
        return miss(f"{name}的独立价格或币种 · "+" ".join(evidence))
    notes.update(t for t in evidence if t in ("红价","红价仅展示"))
    # 只有目标单价、币种和余额可复核时才考虑近似文字。数字与图鉴冲突一律跳过该格。
    grades=[t for t in page.labels if t.text in catalog.GRADES and vision.PAGE_SCORE<t.confidence<=1
            and 788<=t.x-dx<=932 and 282<=t.y-dy<=332]
    if len(grades)>1:
        return miss(f"{name}的稀有度")
    grade=grades[0] if grades else None
    exact=bool(entry and vision.PAGE_SCORE<label.confidence<=1 and exact_name(frame,label,dx,dy))
    # 直接同名时省去额外图像处理。漏字或小框失败时，同格图案和说明参与候选消歧。
    icon=None if exact else catalog.picture(frame,i,place=places[i])
    actual=catalog.match(label.text,body,value,tag,picture=icon,rarity=grade.text if grade else None,verified=exact)
    if (not actual and exact and not tag and grade and entry.rarity==grade.text
            and value-entry.base in (2,3,5) and sum(word in body for word in entry.terms)>=2):
        # 截图底部遮挡了情绪行时，名称和价签仍可展示，但不得仅由差价反推能力或加入购物候选。
        return Listing(i,entry.name,value,"","词条待核")
    if not actual and entry and entry.family=="火漆印章" and not tag and value==entry.base:
        # 取悦的图案与生息混淆，但同格完整标题、愉悦与 1.5 效果、实价 7 一致。
        # 此路径仅展示未参与选购的印章，不向购买接口签发图标矛盾的候选。
        shown=catalog.match(label.text,body,value,rarity=grade.text if grade else None,verified=False)
        if shown and shown.name==entry.name:
            return Listing(i,entry.name,value,"","名称和说明")
    if not actual:
        grade_name=grade.text if grade else "未定"
        return miss(f"{name}交叉核对 · {value}则 · {tag or '无词条'} · {grade_name} · 图案{icon or '未定'}")
    source="名称" if exact else "图案" if icon else "效果"
    if notes:
        source+="·"+"·".join(sorted(notes))
    return Listing(i,actual.name,value,tag,"补读·"+source if label is local else source)


def _check_resources(page):
    """对真实弹窗和局外资源始终停机，即使刚发出了购买指令也不能跳过。"""
    page.check_update()
    if page.has("网络异常","网络连接失败","重新登录","连接已断开"):
        raise RuntimeError("桌边服务出现网络或登录异常，已停止选购")
    if page.has("确认","是否","取消","使用道具","补充","支付","行程","精力","体力",
                "铁币","消耗","兑换","古董币","充值","背包","登录","领取奖励","确定","退出","放弃"):
        raise vision.ResourcePrompt("桌边服务出现账户资源或确认项，已停止选购")


def _receipt_scrap(t):
    """仅标记回执动画里需要丢弃的价签碎片，绝不把它作为收货、付款或导航的凭据。"""
    return vine_ui._price_tag(t,transition=True)


def _empty_slot(page,frame,slot,*,places=None):
    """核对同一个已清空的格子。只缺商品文字不能证明购买成功，正向读到暂无道具才能结清。"""
    place=(_grid(page,frame) if places is None else places)[slot]
    if place is None:
        return False
    dx,dy=place
    if any(("购买" in t.text and abs(t.x-873-dx)<=75 and abs(t.y-477-dy)<=25)
           # 售空格会透出背景文字。只拦本格真实名称、品级和仍在的购买价签。
           or (575<=t.x-dx<=749 and 276<=t.y-dy<=343 and catalog.lookup(t.text))
           or (575<=t.x-dx<=949 and 276<=t.y-dy<=343 and t.text in catalog.GRADES)
           for t in page.labels):
        return False
    # 位置已经来自当前帧的上、下两格排序，不再把邻格的“暂无道具”借来核销。
    area=(650+dx,427+dy,747+dx,476+dy)
    def empty_tags(source):
        return [a for a in source.labels if a.text=="暂无道具" and a.bounds
                and area[0]<=a.x<=area[2] and area[1]<=a.y<=area[3]]
    labels=empty_tags(page)
    if len(labels)>1:
        return False
    if labels and labels[0].confidence>=.65:
        return True
    # 第五店实拍整页“暂无道具”约 .617，局部 .71。先复读原图同格，不丢掉安全的已付款现场。
    # 货位已重定位，仅补足同格完整文字边缘，不再叠加一次整页搜索位移。
    local=empty_tags(vision.sections(frame,((594+dx,401+dy,803+dx,502+dy),)))
    if len(local)>1 or local and labels and not local[0].same_detection(labels[0]):
        return False
    if local and local[0].confidence>=.65:
        return True
    x,y=((local or labels)[0].x,(local or labels)[0].y) if local or labels else (695+dx,453+dy)
    boxes=[(x-w,y-h,x+w,y+h) for w,h in ((48,14),(50,17),(53,16))]
    words=vision.words_at(frame,*(box for box in boxes if 0<=box[0]<box[2]<=1920 and 0<=box[1]<box[3]<=1080))
    hits=sum(w=="暂无道具" and vision.PAGE_SCORE<score<=1 for w,score in words)
    return hits>=2 or hits==1 and bool(local or labels) or layout.empty_word(frame,dx,dy)


def _inventory(page,frame,shelf,*,cleared=(),verified=False):
    """四格已逐一取图并确认售空标识时复用空位，单独调用仍按实物查空格。"""
    if not shelf:
        return None
    entries={item.slot:item for item in shelf.listings}
    inventory=[]
    for slot in range(4):
        item=entries.get(slot)
        if item:
            inventory.append((item.name,item.trait,item.price))
        elif slot in cleared or not verified and _empty_slot(page,frame,slot):
            inventory.append(None)
        else:
            inventory.append("未识别")
    # 两件已知便能证明货架已展开，仍需检查真实钱包、刷新按钮和前后货架变化。
    return tuple(inventory) if inventory.count("未识别")<=2 else None


def receipt_frame(ctx,page,frame,*,backup=None,disputes=None,issues=None):
    """仅在已经发出一笔局内交易后读取回执。动画碎片只允许等待，不能作为可点击界面返回。"""
    _check_resources(page)
    try:
        # 到账只看已知商店的余额、持有数和原格。右侧印章与这笔知情者或汽水无关。
        return _read_checked(page,frame,slots=(),receipt=True,backup=backup,disputes=disputes,issues=issues)
    except (vision.ManualNotice,vision.TimedOverlay):
        raise
    except vision.ResourcePrompt as exc:
        # 实测第 2 店在第二件拉格成交时，价签短暂叠在原空位上，甚至连读成别的字。
        # 此处只等回执，绝不根据残帧购买、走下一回合或验收；真实账号、更新以及
        # 局外费用仍由资源检查和下面的剩余标签识别。到期后仍不清楚则封存本局选购。
        page.check_update()
        if page.blocking_notice() or page.has("使用道具","验证码","抽取","删除确认","确认购买","购买铁币"):
            raise
        # 只容许明确的成交浮字或格内短价签。其余购买、账号和费用字样原样交回公共保护。
        store=vine_ui.shop_heading(page) and page.has("下一回合")
        scraps=[t for t in page.labels if _receipt_scrap(t)
                or store and (t.text in ("购买成功","已购买") or vine_ui._blurred_ticket(t))]
        if not scraps:
            raise
        vision.Page(tuple(t for t in page.labels if t not in scraps)).safe()
        overlap="成交浮字与价签重叠"
        if issues is not None:
            issues.append(overlap)
        clicks.failed(ctx,"read",frame=frame,error=exc,pending=True,receipt_issues=overlap)
        ctx.log("等待交易动画结束 · 价签位置 "+" ".join(f"({t.x},{t.y})" for t in scraps[:5]))
        return None


def read(page,frame,*,slots=range(4),receipt=False,issues=None,places=None,backup=None,disputes=None):
    """读取已确认的普通桌边服务。教程与过渡帧不选购，遇到账户货币和确认提示立即停止。"""
    _check_resources(page)
    return _read_checked(page,frame,slots=slots,receipt=receipt,issues=issues,places=places,
                         backup=backup,disputes=disputes)


def _read_checked(page,frame,*,slots,receipt,issues=None,places=None,backup=None,disputes=None):
    """普通选购与已发送回执都先核实资源提示一次，再在同一页读实际余额和格位。"""
    def wait_for(field):
        """只标出本次交易缺项，不改变正常选货的分支或授权。"""
        if receipt and issues is not None:
            issues.append(field)
        return None

    if page.has("点击","进入下一回合","现在让我们","收买","教学","引导"):
        return wait_for("教学或操作提示")
    # 购买后“下一回合”会扫光变淡。复用入口的小框补读，仍不清晰就等下一帧，期间没有输入。
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return wait_for("商店导航尚未稳定")
    clean=vine_ui.stable_shop_content(page)
    if clean is None:
        return wait_for("货架价签过场")
    clean.safe()
    from modules.vine.table import shop_overlap
    if shop_overlap(page):
        return wait_for("胜利奖励遮挡")
    # 普通构筑只买知情者和拉格，右边的火漆印章数量不参与定价、选货或成交判定。
    if not clean.only(("桌边服务",),(435,206,590,287)):
        return wait_for("桌边服务标题")
    if not clean.only(("下一回合",),(1130,928,1273,996)):
        return wait_for("下一回合按钮")
    if receipt:
        slots=()
    holder=_holder(clean,(243,196,414,269),receipt=receipt)
    counts=_receipt_counts(clean,frame,holder) if receipt else None
    conflicts=[]
    # 回执缺读时同样允许在实际票根旁重新量取整串数字，不用预计金额筛选读数。
    balance=money(clean,frame,conflicts=conflicts)
    observed=balance is not None
    if conflicts and disputes is not None:
        disputes.update(conflicts)
    if (not observed and not conflicts and not disputes and type(backup) is int and 0<=backup<=999
            and layout.wallet_offset(clean,frame,require_ticket=True) is not None):
        # 同一局内已有实收和实付明细。当前帧若另有清楚数字，不能以备查覆盖。
        visible=layout.value_label(clean,frame)
        if not visible or int(layout.balance_text(visible.text))==backup:
            balance=backup
    if (counts is None and not holder) or balance is None:
        if issues is not None:
            if counts is None and not holder:
                issues.append("持有数与容量")
            if balance is None:
                issues.append("余额读数冲突" if conflicts else "左上票根与秘密线索余额")
        return None
    # 单价不依赖余额拼读。仅在直接读价失败时尝试原图拼读。
    if places is None:
        places=_grid(page,frame) if slots else ()
    listings=tuple(item for i in slots if (item:=_item(page,frame,i,balance,places,issues=issues)))
    offers=tuple(offer for item in listings if (offer:=item.offer()))
    used,total=counts or map(int,_holder_text(holder.text)[3:].split("/"))
    return Shelf(balance,used,offers,listings,total,observed)


class Visit:
    """按当前货架、线索与槽位选择。买入和更换只在查清上一笔后再决定。"""

    def __init__(self,enabled=False):
        """只接受用户显式启用的布尔值。同一局的已发请求由当前实例跟踪。"""
        if type(enabled) is not bool:
            raise ValueError("普通局选购开关必须为布尔值")
        self.enabled=enabled
        self._receipt_frame=None
        self.funds=shop_budget.ClueBalance()
        self.opening_checked=False
        self.last_source=None
        # 仅在尚未进局或有本次请求待回读时阻止下一次输入。
        self.blocked=True
        self.live_only=False
        self.sync_price=False
        self.skip_old_change=False
        # 只有临按明确未发才会撤销预登记。重进时遗留的待核格不能靠仍然在售认定未发。
        self.pending_slots=frozenset()
        self.preview_round=None
        self.spent=0
        self.fees=0
        self.rolls=0
        self.picks=0
        self.bought=[]
        self.shown=False
        self.swap_target=None
        self.swap_seller=None
        self.swap_pictures=None
        self.exchange_seen=False
        # 当前已送出的临时线索购买，只保存核价时的货架与商品，绝不保存或重放鼠标动作。
        self.pending=None
        self.pending_action=None
        # 仅保留一次已按下的货品与原余额用于下一回合读回，不存点击位置和操作权限。
        self.delivery=None
        # 换货失败时单列原始差额，补核只限紧接着的一轮，不在新店重放旧动作。
        self.delayed_change=None
        # 只记未按下时原货架的核价证据，不持有鼠标落点。恢复购买需另取两帧，不能直接用旧页。
        self.recheck_store=None

    def use_current(self,ctx,state):
        """没有可恢复的完整进度时，以当前货架为起点。旧档不发动作，不覆盖未识别的老道具。"""
        if not self.enabled or self.pending is not None:
            return
        self.blocked=False
        self.recheck_store=None
        self.funds=shop_budget.ClueBalance()
        self.sync_price=True
        if not self.live_only and getattr(vars(ctx).get("vine_book"),"previous_change",False):
            # 旧档仅记录了请求，无法证明是否生效。本店不重发换货，仍可选择眼前的商品。
            self.skip_old_change=True
            ctx.log("旧档有换货请求，本店不重复换货，按现有货架买入")
        self.live_only=True
        state["live_shop"]=True
        state.pop("from_lobby",None)
        ctx.log("普通局接手 · 按当前线索、货架与空位选购，不依赖历史累计开支")

    def _funds_key(self,ctx,state):
        """同一前台代次内使用收支备查。直接接手且没有回合标题时只在眼前这一店有效。"""
        identity=_shop_round(ctx,state)
        if identity and not identity[1] and self.live_only and ctx.phase=="vine_shop":
            return (ctx.focus_epoch,identity[0],"当前店")
        if not identity or not re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",identity[1]):
            return None
        return (ctx.focus_epoch,*identity)

    def income(self,ctx,state,page,frame,marker):
        """已核实胜利横幅才记录合计，不为记账重复取帧或重按翻页。"""
        key=self._funds_key(ctx,state)
        if (not self.enabled or self.blocked or not key or marker!="回合"+key[-1]
                or self.funds.last_banner==key or self.pending is not None):
            return
        value=_won_income(page,frame)
        self.funds.won(key,value)
        if value is None:
            ctx.log(f"第 {key[-1]} 回合 · 收入合计未读清，进店以画面余额为准")
        else:
            cash=self.funds.available(key)
            extra=f" · 收支备查 {cash} 则" if cash is not None else ""
            ctx.log(f"第 {key[-1]} 回合 · 胜利页实收 {value} 则"+extra)

    def after_focus(self,ctx,state):
        """切回先核原单。已发的只查实际余额与货格，明确未发的保留商品身份，重建本帧证据。"""
        if self.pending is not None:
            act=vars(ctx).get("_last_click")
            if (not self.recheck_store or act is not self.pending_action or not click_result.returned(ctx,act)
                    or not act.attempted or act.phase!="vine_shop" or act.retries or act.finished or act.requested):
                clicks.failed(ctx,"receipt",pending=True)
                raise RuntimeError("切回后未核实原店唯一送达，保留待核，不重发")
            self.verify_pending(ctx,state,resumed=True)
            self.recheck_store=None
            return
        if self.blocked or self.recheck_store is None or getattr(vars(ctx).get("vine_book"),"change_pending",False):
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("商店仍有未结操作，未继续选购")
        original,item,pictures=self.recheck_store
        check=reading.Step(ctx)
        for image in check.frames():
            if image is None:
                continue
            page=vision.recognized(image)
            if page.blocking_notice():
                incidents.signal(ctx,"blocked",frame=image)
                raise RuntimeError("切回原店时出现未确认的提示，未选购")
            try:
                page=vine_ui.shop_labels(page,image)
                places=_grid(page,image)
                actual=read(page,image,slots=(item.slot,) if item else range(PER_VISIT),places=places)
                if actual is None or not actual.listings and (item or len(_vacancies(pictures))!=PER_VISIT):
                    continue
                if ((actual.money,actual.count,actual.capacity)!=(original.money,original.count,original.capacity)
                        or not _store_identity(page,state.get("chapter"),state.get("round"))):
                    incidents.signal(ctx,"vine_shop",frame=image)
                    raise RuntimeError("切回后原店、回合或持有状态已变，未继续交易")
                needed=(item.slot,) if item else range(4)
                photos=_pictures(image,page,places=places,cleared=_vacancies(pictures),slots=needed)
                if any(photos[i] is None or pictures[i] is None for i in needed):
                    continue
                if item:
                    slot=next((t for t in actual.listings if t.slot==item.slot),None)
                    if not slot or slot.source=="词条待核":
                        continue
                    same=slot.offer()==item
                else:
                    price=change_price(page,image,actual.money,receipt=True)
                    if price is None:
                        continue
                    # 更换涉及整屏。原有的展示品同样要核对，不能只比较参与构筑的商品。
                    def listed(shelf):
                        return {o.slot:(o.name,o.price,o.trait) for o in shelf.listings}
                    known=listed(actual)
                    prior=listed(original)
                    if not prior.keys()<=known.keys():
                        continue
                    same=(price==shop_budget.FIRST_PRICE+self.rolls and actual==original
                          and all(known[i]==value for i,value in prior.items()))
                if not same or not _same_pictures(pictures,photos,item):
                    incidents.signal(ctx,"vine_shop",frame=image,sent_count=0)
                    self.use_current(ctx,state)
                    ctx.log("原报价未发送，切回后按当前货架重新选购")
                    return
                if check.check():
                    # 保留原图案供后续每一帧否决，当前图不能替换旧证据或签发购买许可。
                    return
            except (vine_ui.Moving,vision.TimedOverlay) as exc:
                incidents.signal(ctx,"read",frame=image,error=exc,sent_count=0)
        self.use_current(ctx,state)
        ctx.log("原报价未发送，丢弃旧货架并重新识别")

    def leave(self):
        """进入下一回合后，下一家商店的换货价格从首档开始。"""
        self._receipt_frame=None
        if self.funds.key and self.funds.key[-1]=="当前店":
            self.funds=shop_budget.ClueBalance()
        self.sync_price=False
        self.skip_old_change=False
        self.pending_slots=frozenset()
        self.preview_round=None
        self.picks=0
        self.rolls=0
        self.shown=False
        self.recheck_store=None
        self.swap_target=self.swap_seller=self.swap_pictures=None
        self.exchange_seen=False

    def _restore_hand(self,state,record,observed):
        """只在原局已复核后重建确已到账的部分。最后一手未结的成长不追加，也不恢复余额。"""
        Carry(record.stacks,record.saturated,record.fees,bonus=record.bonus).for_restore(record.items)
        try:
            chapter=record.chapter or state.get("chapter",0)
            rebuilt=build.rebuild(record.items,chapter,observed=observed)
        except ValueError as exc:
            raise Mismatch("实读上限与原手知情者购买顺序不符") from exc
        growth.restore(rebuilt,record.stacks)
        growth.restore(rebuilt,record.saturated,growth.FULL)
        bonus_rules.restore(rebuilt,record.bonus)
        self.bought=list(record.items)
        self.fees=record.fees
        self.spent=self.fees+sum(o.price for o in record.items)
        state.update(rebuilt)

    def restore(self,ctx,state,record,*,chapter=0,progress=None):
        """中断接手时核对原余额、本店商品和此前已核对的清单，复核两帧余额、持有数及空位。"""
        if isinstance(record,HandRecord):
            if (not self.enabled or self.spent or self.picks or state["knowers"] or state["levels"]
                    or type(record.money) is not int or not 0<=record.money<=999
                    or not isinstance(record.items,tuple)
                    or any(not isinstance(o,build.Offer) or not (entry:=catalog.lookup(o.name))
                           or entry.cost(o.trait)!=o.price
                           for o in record.items)):
                raise Mismatch("手牌记录的道具或开销无法复核")
            # 比对两帧完全一致的牌面。先在副本中恢复，避免异常导致只有部分记录生效。
            def verify_hand(image):
                return record.evidence(image,allow_advanced=True,progress=progress)
            confirmed=_confirm_pair(ctx,verify_hand,"牌序、回合、余额或持有图案未能连续核实")
            self._restore_hand(state,record,confirmed[-1])
            return
        balance,items,*prior=record
        earlier=prior[0] if prior else ()
        extra=prior[1] if len(prior)==2 else 0
        carry=extra if isinstance(extra,Carry) else Carry(extra)
        if (not self.enabled or type(balance) is not int or not 0<=balance<=999
                or len(prior)>2 or not isinstance(earlier,tuple) or not isinstance(items,tuple)
                or len(items)>PER_VISIT
                or any(not isinstance(o,build.Offer) for o in earlier+items)
                or len({o.slot for o in items})!=len(items) or self.picks or self.spent
                or state["knowers"] or state["levels"]):
            raise Mismatch("接手记录不是本局完整的商品列表")
        # 本店刚买的知情者不可能在过关前生效。先核对有旧持有记录，再读取本店。
        carry.for_restore(earlier)
        cost=sum(o.price for o in items)
        total=cost+sum(o.price for o in earlier)+carry.fees
        if not 0<=cost<=balance:
            raise Mismatch("本店支出与原余额不符")
        expected=sum(o.is_knower for o in earlier+items)
        # 角色和策略档位都来自同一个候选。未识别角色时仍能按当前货架购买，不猜旧构筑。
        role=gambit_rules.DECKS.get(chapter)
        # 候选必须来自本次末行，已结交易的图案只作原店核验。旧记录和未发预登记均无购买资格。
        book=vars(ctx).get("vine_book")
        if (not book or not book.candidate or book.candidate[0] is not record
                or not (marks:=book.profile.get("shop_marks")) or not (turn:=book.profile.get("round"))
                or role is None or book.profile.get("chapter")!=chapter
                or not (tier:=book.profile.get("tier")) or state.get("chapter") not in (None,0,chapter)
                or state.get("tier") not in (None,0,tier)):
            raise Mismatch("原店货架、回合或角色凭据不完整")
        empty={item.slot for item in items}
        pending_slots=book.profile.get("pending_slots",frozenset())
        def same_store(frame):
            """逐帧从同一货架核实余额、持有数、更换标价与已清空的原货位，不借前一帧补数字。"""
            page=vision.scan(frame)
            page=vine_ui.shop_labels(page,frame)
            places=_grid(page,frame)
            current=read(page,frame,slots=tuple(empty),places=places)
            if not current or not current.observed or (current.money,current.count)!=(balance-cost,expected):
                return False
            if not build.capacity_matches(current.capacity,chapter,sum(o.expands for o in earlier+items)):
                return False
            if not _store_identity(page,chapter,turn):
                return False
            ctx.check()
            if change_price(page,frame,current.money,receipt=True)!=shop_budget.FIRST_PRICE+carry.rolls:
                return False
            if not _matching_marks(marks,_shop_marks(page,frame,empty,expected,places=places)):
                return False
            for item in items:
                ctx.check()
                if any(o.slot==item.slot for o in current.stock) or not _empty_slot(page,frame,item.slot,places=places):
                    return False
            return current.capacity
        observed=_confirm_pair(ctx,same_store,"余额、持有数、换货标价或原货位未连续核实")
        try:
            rebuilt=build.rebuild(earlier+items,chapter,observed=observed)
        except ValueError as exc:
            raise Mismatch("实读上限与原店知情者购买顺序不符") from exc
        growth.restore(rebuilt,carry.stable)
        growth.restore(rebuilt,carry.saturated,growth.FULL)
        bonus_rules.restore(rebuilt,carry.bonus)
        state.update(rebuilt)
        self.spent,self.picks=total,len(items)
        self.fees,self.rolls=carry.fees,carry.rolls
        self.bought=list(earlier+items)
        self.pending_slots=pending_slots

    def recover_first_shop(self,ctx,state,record,turn):
        """同窗列表续局落在首排时，对照上一手的有序徽记，不推算末手的分数、收入或成长。"""
        role=gambit_rules.DECKS.get(record.chapter)
        count=sum(o.is_knower for o in record.items)
        if (not role or not record.badges or turn!=record.turn[0] or state.get("chapter")!=record.chapter
                or not state.get("tier") or state["knowers"] or state["levels"]):
            raise Mismatch("原牌桌与当前店缺少相邻进度或持有图案")
        def first_row(image):
            page=vine_ui.shop_labels(vision.scan(image),image)
            places=_grid(page,image)
            current=read(page,image,places=places)
            if (not current or not current.observed or current.money<record.money
                    or current.count!=count
                    or not build.capacity_matches(current.capacity,record.chapter,sum(o.expands for o in record.items))
                    or not _store_identity(page,record.chapter,turn)
                    or len(current.listings)!=PER_VISIT):
                return False
            ctx.check()
            marks=_shop_marks(page,image,set(),count,places=places)
            if (not same_badges(record.badges,marks[PER_VISIT:])
                    or change_price(page,image,current.money,receipt=True)!=shop_budget.FIRST_PRICE):
                return False
            return current.money,marks,current.capacity
        def same_row(first,second):
            return first[0]==second[0] and first[2]==second[2] and _matching_marks(first[1],second[1])
        confirmed=_confirm_pair(ctx,first_row,"续局首排、原持有图案或换货标价未核实",same=same_row)
        self._restore_hand(state,record,confirmed[2])

    def save_hand(self,ctx,page,turn,cards,frame=None,*,stacks=0,saturated=0,prior_slots=0,
                  bonus=bonus_rules.EMPTY,recent=()):
        """记录已确认的手牌和成长层数。prior_slots 为未识别的旧局占位数，有占位时不写档。"""
        book=vars(ctx).get("vine_book")
        # 已在牌桌看到新手，旧档不能再影响下一家商店。
        self.skip_old_change=False
        # 原局接手时未识别的槽位没有可复建的名称。只在当前局使用占位，避免写出不完整的存档。
        if self.blocked or not self.enabled or prior_slots:
            return
        # 不保存时只取开局起点。保存不得换掉随后 play 要用的牌桌帧。
        opening=(not self.opening_checked and turn[0].startswith("1/")
                 and vars(ctx).get("vine_chapter_id") is not None)
        saving=book is not None and not book.memory_only and not self.live_only
        if frame is None or not (opening or saving):
            return
        check=reading.Step(ctx)
        if not check.check() or frame is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
            return
        balance=hand_money(page,frame)
        if opening:
            self.opening_checked=True
            if balance is not None:
                key=(ctx.focus_epoch,ctx.vine_chapter_id,"0/"+turn[0].split("/")[1])
                self.funds.observe(key,balance)
                ctx.log(f"局内线索 · 牌桌起点 {balance} 则，游戏实读优先")
        if not saving:
            return
        if balance is None:
            incidents.signal(ctx,"read",frame=frame,expected="牌局")
            ctx.log("本手存档余额未读齐，跳过本次快照")
            return
        count=sum(o.is_knower for o in self.bought)
        signs=()
        if 2<=count<=len(BADGE_ROWS):
            signs=badges(frame,count,holder=hand_holder(page,count))
            if not signs:
                incidents.signal(ctx,"read",frame=frame,expected="牌局")
                ctx.log("本手持有图案未读齐，快照仅供同一手核对")
        if not check.check() or frame is not ctx._frame:
            return
        record=HandRecord(tuple(turn),tuple(c["card"] for c in cards),balance,tuple(self.bought),
                          signs,stacks,saturated,self.fees,getattr(ctx,"vine_chapter_id",0),bonus)
        if not book.remember(record,recent=recent):
            incidents.signal(ctx,"unstable",frame=frame,expected="牌局")
            ctx.log("本手快照未保存，继续使用本局已核状态")

    def purchase(self,ctx,page,frame,state):
        """过场仅补读。异常一经确认即中止，不再选货、刷新或发送后续操作。"""
        try:
            return self._purchase(ctx,page,frame,state)
        except Exception as exc:
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",frame=ctx._frame,error=exc,
                                 pending=self.pending is not None or self.blocked)
            raise

    def dismiss_detail(self,ctx,page,frame,state):
        """接回原店和普通选购共用收起回读。仅处理已展开的持有卡，不解除选购或回执锁。"""
        from . import holdings
        if not holdings.panel_visible(page):
            return page,frame
        if self.pending is not None or self.pending_action is not None or self.delivery or self.delayed_change:
            restart.fail(ctx,"receipt",frame=frame,pending=True)
        panel=reading.Step(ctx)
        for image in panel.frames(initial=frame):
            if image is None:
                continue
            view=page if image is frame else vision.scan(image)
            if image is not frame and not holdings.panel_visible(view):
                return view,image
            sent=ctx.delivered
            restored=holdings.dismiss(ctx,view,image,state)
            if restored is not None:
                return restored
            if ctx.delivered!=sent:
                restart.fail(ctx,"same_page",frame=ctx._frame)
        restart.fail(ctx,"vine_shop",frame=ctx._frame)

    def _purchase(self,ctx,page,frame,state):
        if self.pending is not None:
            restart.fail(ctx,"receipt",frame=frame,pending=True)
        if not self.blocked:
            page,frame=self.dismiss_detail(ctx,page,frame,state)
        self.read_issue="钱包或持有数量"
        check=reading.Step(ctx)
        # 与本次选购共用截止点，常规重读后仅判离店，不再进选购或重发其他动作。
        exit_until=retrying.static_window(ctx,check.until)
        self._item_reread=False
        delivered=ctx.delivered
        for image in check.frames(initial=frame):
            if image is None:
                continue
            # 纯平移已由 Step 丢弃旧图。仍在本组预算内复核原格图案，不能叠加一次失焦重读。
            if image is not ctx._frame or ctx.frame_epoch!=ctx.focus_epoch:
                continue
            try:
                view=page if image is frame else vision.scan(image)
                result=self._purchase_once(ctx,view,image,state,check)
            except (vine_ui.Moving,vision.TimedOverlay) as exc:
                if self.pending is not None or self.blocked or ctx.delivered!=delivered:
                    clicks.failed(ctx,"receipt",frame=ctx._frame,error=exc,pending=True)
                    restart.fail(ctx,"receipt",frame=ctx._frame,error=exc,pending=True)
                incidents.signal(ctx,"unstable",frame=image,error=exc,sent_count=0)
                result=None
            if result is not None:
                self.recheck_store=None
                return result
            # 仍未按下才允许重读。原商品和换货价一旦明确就锁定，不因缺字改买其他货品。
            if not self.pending and not self.blocked and ctx.delivered==delivered:
                incidents.signal(ctx,"read",frame=check.frame,expected="牌局",sent_count=0)
                ctx.log(f"桌边服务 · {self.read_issue} · 尚未核实，未发送，重读原项")
            if self.pending is not None or self.blocked or not check.check(reading=True):
                restart.fail(ctx,"vine_shop",frame=check.frame,pending=self.pending is not None)
        # 本店选购是可选动作。只在能证实没有送达、没有在途账和页面仍属于同一局时
        # 放弃这一次机会。离店由下一回合按钮的独立双帧看护执行，不复用购物时的坐标。
        def can_leave():
            return (ctx.delivered==delivered and not self.blocked and self.pending is None
                    and not self.delivery and not self.delayed_change and self.pending_action is None
                    and not getattr(vars(ctx).get("vine_book"),"change_pending",False)
                    and not getattr(ctx.run_record,"pending",None) and not (ctx.ledger and ctx.ledger.pending())
                    and check.check() and click_result.unsent(ctx,check.bound))
        if can_leave():
            for _ in retrying.observations(ctx,1,exit_until):
                if not check.check(reading=True) or ctx.delivered!=delivered:
                    break
                image=check.take()
                if image is None:
                    continue
                if not can_leave():
                    break
                try:
                    view=vine_ui.shop_labels(vision.scan(image).check_update(),image)
                except (vine_ui.Moving,vision.TimedOverlay) as exc:
                    incidents.signal(ctx,"unstable",frame=image,error=exc,sent_count=0)
                    continue
                from modules.vine.table import shop_overlap
                from . import holdings
                _check_resources(view)
                identity=_shop_round(ctx,state)
                if (identity and _store_identity(view,*identity)
                        and (content:=vine_ui.stable_shop_content(view)) is not None
                        and not holdings.panel_visible(view) and not shop_overlap(view)
                        and not view.has("确认","取消","是否","补充","领取","放弃","支付")
                        and content.safe().only(("桌边服务",),(435,206,590,287))
                        and view.only(("下一回合",),(1130,928,1273,996))
                        and can_leave()):
                    self.recheck_store=None
                    if self.swap_target is not None:
                        # 旧卡已有独立出售回执。换入未发且原格一直无法复核，保留空位，不改买其他格。
                        self.swap_target=self.swap_seller=self.swap_pictures=None
                        ctx.log(f"旧卡已售 · {self.read_issue}仍未核清，换入未发，保留空位并核对下一回合")
                    else:
                        ctx.log(f"本店{self.read_issue}连续未读清，已核实未发送，保留已有构筑并核对下一回合")
                    return False
        restart.fail(ctx,"vine_shop",frame=check.frame,limit=retrying.MAX_RETRIES)

    def _pricing_state(self,page,state):
        """未读到店内回合时允许按本次列表进度规划。临按、账户和收支仍只使用原始状态。"""
        if (self.preview_round and not state.get("round")
                and _store_identity(page,state.get("chapter"),self.preview_round)):
            return dict(state,round=self.preview_round)
        return state

    def _purchase_once(self,ctx,page,frame,state,check):
        """在一帧中选出目标并核价。返回真表示已发出，假表示无需买，空值仅表示尚未操作且可以重读。"""
        if not self.enabled or self.blocked or self.pending is not None:
            return False
        ctx.check()
        from . import holdings
        if holdings.panel_visible(page):
            self.read_issue="下单前核对知情者详情已收起"
            return None
        # 商店“下一回合”在 979 到 968 之间滑动。它只标识商店，交易另认本格、钱包与价签。
        self.read_issue="钱包、页面或持有数量"
        quote_epoch=ctx.frame_epoch
        issues=[]
        places=_grid(page,frame)
        key=self._funds_key(ctx,state)
        backup=self.funds.available(key)
        # 原单未发只补本格，售后也只看约定换入格。换货涉及整排，仍要重读四格。
        locked=self.recheck_store[1] if self.recheck_store is not None else self.swap_target
        slots=(locked.slot,) if locked is not None and self.shown else range(PER_VISIT)
        before=read(page,frame,slots=slots,issues=issues,places=places,backup=backup)
        price_conflicts=[issue for issue in issues if _PRICE_CONFLICT in issue]
        if price_conflicts:
            ctx.log("桌边价签补读 · "+"；".join(price_conflicts))
            # 冲突只否决本格。其它商品和更换有各自独立的实价与临按检查。
            incidents.signal(ctx,"read",frame=frame,error=RuntimeError(_PRICE_CONFLICT),sent_count=0)
        if not before:
            self.read_issue=issues[-1] if issues else "桌边标题或下一回合按钮"
            return None
        if (issues and before.listings and not self.shown and not self.picks
                and not self._item_reread and not self.recheck_store):
            # 出现可读货品和缺项并存时也给缺项一次新帧机会，禁止首帧直接放弃原格。
            # 仍读不明的格不拖累同排。取图、留证和延迟都复用 purchase 的同一个公共步骤。
            self._item_reread=True
            self.read_issue="本排局部识别缺项 · "+"；".join(issues)
            incidents.signal(ctx,"read",frame=frame,expected="牌局",error=RuntimeError(self.read_issue),sent_count=0)
            return None
        if (not before.listings and not self.picks and not
                (self.live_only and all(_empty_slot(page,frame,i,places=places) for i in range(PER_VISIT)))):
            # 已经售空的旧店仍可考虑换货。整排既无商品也无售空迹象才需要等待。
            self.read_issue="新货架尚未显示"
            return None
        # 正常局每个新增分母都要有已确认的狂热来源。直接接手时只给实占的未知旧槽留余量。
        known=state["knowers"]
        extra=sum(k.get("extra_slot",0) for k in known)
        unknown=max(0,before.count-len(known)) if state.get("live_shop") else 0
        if not build.capacity_matches(before.capacity,state.get("chapter"),extra,unknown):
            # 尚未点选。先让公共读图步骤换帧核实局内持有栏，不能因单帧分母跳动退出整局。
            self.read_issue=f"上限 {before.capacity} 与实际角色、已确认扩容 {extra} 及旧槽位 {unknown}"
            return None
        if state.get("capacity",before.capacity)!=before.capacity:
            self.read_issue="持有栏上限与上次已核分母不一致"
            return None
        if state.get("live_shop") and before.count!=build.occupied(state):
            # 旧局可见的实占格只参与容量判断。未识别的名称和加成不会混到本次成交中。
            if before.count<len(state["knowers"]):
                self.read_issue="当前持有数与本次已买入的知情者数量"
                return None
            state["prior_slots"]=before.count-len(state["knowers"])
            ctx.log(f"按实读持有 {before.count}/{before.capacity} 选购 · 旧道具占 {state['prior_slots']} 格")
        if before.count!=build.occupied(state):
            self.read_issue=f"持有数 {before.count} 与已核实槽位 {build.occupied(state)}"
            return None
        identity=_shop_round(ctx,state)
        if not identity:
            self.read_issue="本店与本次牌桌的回合或角色"
            return None
        if not _store_identity(page,*identity):
            restart.fail(ctx,"wrong_view",frame=frame,expected="牌局")
        if before.observed:
            if backup is not None and before.money!=backup:
                incidents.signal(ctx,"unstable",frame=frame,expected="牌局",sent_count=0)
                # 原单未发送才可撤销旧报价。实读与收支冲突时丢弃备查，新图重新读整栏。
                if self.recheck_store is not None:
                    if not click_result.unsent(ctx,check.bound):
                        restart.fail(ctx,"receipt",frame=frame,pending=True)
                    self.recheck_store=None
                self.funds=shop_budget.ClueBalance()
                self.read_issue="实读余额与本轮收支不一致"
                ctx.log(f"线索实读 {before.money}，备查 {backup} · 作废备查，重新核实本店")
                return None
            self.funds.observe(key,before.money)
        state["capacity"]=before.capacity
        if self.live_only and not self.recheck_store and holdings.review_existing(ctx,state,before,page,frame,identity):
            return True
        source=(key,before.observed,before.money)
        if self.last_source!=source:
            if not before.observed:
                ctx.log(f"线索栏暂缺 · 按当局已核收支补读 {before.money} 则，仍按游戏价签选货")
            elif not self.shown:
                ctx.log(f"线索栏实读 {before.money} 则"+(" · 与收支一致" if backup is not None else " · 本店校准"))
            self.last_source=source
        # 每次真实成交后重估下轮需求。仅在本局状态内使用，不读取局外行程或奖励。
        if not self.shown and not self.picks and not self.rolls and not self.pending_slots:
            # 首排可能在第一笔临按前中断。只复用已核的本帧，缺图案不等待、不影响选购。
            self._remember_shop(ctx,state,before.money,page,frame,places=places,opening=True)
            if self.blocked:
                restart.fail(ctx,"receipt",frame=frame,pending=True)
        cleared=self._cleared()
        if any(o.slot in cleared for o in before.listings):
            # 本排已结清的格子重现旧价签时不能再买。其余格仍按本帧原价和临按证据独立判断。
            incidents.signal(ctx,"unstable",frame=frame,expected="牌局",sent_count=0)
        available=tuple(o for o in before.stock if o.slot not in self.pending_slots and o.slot not in cleared)
        # 只有本局同代次、同回合横幅的实收可参与选货估值。失焦或收支冲突后不沿用上次收入。
        income=self.funds.gain if key and key==self.funds.last_banner==self.funds.key else None
        state["round_income"]=income if type(income) is int and income>0 else None
        pricing=dict(self._pricing_state(page,state),_score_cache={})
        if locked is None or not self.shown:
            pricing["outlook"]=state["outlook"]=build.outlook(pricing)
        if not self.shown:
            # 只输出图鉴中的标准名、已核实的局内线索价及证据来源，不输出未知文本或私密界面信息。
            ctx.log(before.summary())
            if issues and not self.picks:
                # 首次看到本排时留原判定图。缺单格不拦其余已经核准的候选。
                missing="；".join(issues)
                incidents.signal(ctx,"read",frame=frame,expected="牌局",error=RuntimeError(missing),sent_count=0)
                ctx.log("本排识别缺项 · "+missing)
            policy=shop_budget.limits(pricing)
            if policy:
                source=state.get("round") or ("按列表参考 "+pricing["round"] if pricing.get("round") else "当前货架")
                basis=f"同轮实收 {state['round_income']} 则" if state["round_income"] else "缺同轮收入，仅参考现有余额"
                ctx.log(f"本店策略 · {source} · {basis} · 换货计划留 {policy[0]} 则，优先直接买入合适商品")
            estimated,target=state["outlook"]
            if target:
                action="先补分" if build.under_pressure(state) else "择优升级"
                ctx.log(f"下轮目标 {target} · 起手分按出牌次数折算约 {estimated} · {action}")
            self.shown=True
        from . import exchange
        if self.swap_target is not None and self.recheck_store is None:
            wanted=self.swap_target
            if (wanted not in available or wanted.price>before.money or before.count>=before.capacity
                    or wanted.name in build.order_names(state)):
                self.read_issue=f"售后原排第{wanted.slot+1}格{wanted.name}和可用余额"
                return None
            pictures=_pictures(frame,page,places=places,cleared=cleared)
            if (not self.swap_pictures or pictures[wanted.slot] is None or pictures[wanted.slot] is _VACANT
                    or not _same_pictures(self.swap_pictures,pictures,wanted)):
                self.read_issue="售后原目标格图案"
                return None
            self.recheck_store=before,wanted,pictures
            ctx.log(f"知情者置换 · 确认旧卡已售，重新核价第{wanted.slot+1}格{wanted.name} {wanted.price} 则")
        elif self.recheck_store is None and not self.exchange_seen:
            traded=exchange.inspect(self,ctx,page,frame,state,before,pricing,available,places)
            if traded is not False:
                return traded
        if self.recheck_store is not None:
            original,item,pictures=self.recheck_store
            self.read_issue=f"第{item.slot+1}格图案和价签" if item else "更换前货位"
            # 售后本帧刚确认过的原格已有图案。跨帧的旧报价仍重新定位、逐一比对。
            needed=(item.slot,) if item else range(4)
            current_pictures=(pictures if before is original else
                              _pictures(frame,page,places=places,cleared=_vacancies(pictures),slots=needed))
            if any(current_pictures[i] is None for i in needed):
                return None
            # _shop_round 和 _store_identity 已核本帧，临按仍在独立新帧验证身份。
            if ((before.money,before.count,before.capacity)!=(original.money,original.count,original.capacity)
                    or before is not original and not _same_pictures(pictures,current_pictures,item)):
                # 发送前商品扫光或缺字只能作废本帧，锁住原报价等本次公共补读。
                self.read_issue="原货架图案、余额或持有栏一致性"
                return None
            if item is None:
                if shop_budget.choose(pricing,available,before.money,self.rolls):
                    # 未换货且货架不变，补读发现有价值的商品。放弃原更换意图，下帧重新选货。
                    if not click_result.unsent(ctx,check.bound):
                        restart.fail(ctx,"receipt",frame=frame,pending=True)
                    self.recheck_store=None
                    self.read_issue="补读后的候选商品"
                    return None
                return self._change(ctx,page,frame,state,before,check,places=places,pricing=pricing)
            slot=next((listing for listing in before.listings if listing.slot==item.slot),None)
            if slot is None or slot.source=="词条待核":
                self.read_issue=f"第{item.slot+1}格名称、词条或价格"
                return None
            if slot.offer()!=item:
                self.read_issue=f"第{item.slot+1}格与原报价一致的商品及词条"
                return None
        else:
            # 直接沿用已算出的单件比较，不为日志再识图、重算组合或保留上一次的候选。
            comparisons=[]
            selected=shop_budget.choose(dict(pricing,shop_comparisons=comparisons),available,before.money,self.rolls)
            # 已估价与未能参与的货格分列。只记本地目录中已有的规范名，不读出未知文本。
            if comparisons:
                ranked=sorted(comparisons,key=lambda row:row[0],reverse=True)
                ctx.log("本排比较 · 单件净收益估值 · "+"　".join(
                    f"{q.offer.slot+1}格 {q.offer.name} {key[0]:+.1%}" for key,q in ranked))
            if not self.picks:
                excluded=[]
                for listing in before.listings:
                    if listing.source=="词条待核":
                        excluded.append(f"{listing.slot+1}格词条未清")
                    elif listing.price>before.money:
                        excluded.append(f"{listing.slot+1}格{listing.name}需{listing.price}则，余额{before.money}则")
                    elif listing.name not in build.KNOWERS and listing.name not in build.LAGER:
                        excluded.append(f"{listing.slot+1}格{listing.name}暂未适配")
                    elif listing.name in build.KNOWERS and before.count>=before.capacity:
                        excluded.append(f"{listing.slot+1}格{listing.name}无空位")
                    elif listing.name in build.TRAIT_ONLY and not listing.trait:
                        excluded.append(f"{listing.slot+1}格{listing.name}无可用情绪加成")
                if excluded:
                    ctx.log("本排未参与 · "+"　".join(excluded))
            if not selected:
                reason=before.skip_reason(state)
                if comparisons:
                    _,rejected=max(comparisons,key=lambda row:row[0])
                    reason=f"{rejected.offer.name} 收益未抵成本 · {rejected.reason} · 样例增幅 {rejected.gain:.1%}"
                if self.pending_slots:
                    held="、".join(str(i+1) for i in sorted(self.pending_slots))
                    reason+=f" · 第{held}格旧请求待核，未重发"
                ctx.log("本排不再买入 · "+reason)
                return self._change(ctx,page,frame,state,before,check,places=places,pricing=pricing)
            item=selected.offer
            pictures=_pictures(frame,page,places=places,cleared=cleared)
            if pictures[item.slot] is None:
                self.read_issue="原格图案"
                return None
            self.recheck_store=(before,item,pictures)
            ctx.log(f"选购候选 {item.name} · {selected.reason} · 参考增幅 {selected.gain:.1%}")
        # 此帧的名称、价签和余额已经用于选货。按钮位置只由同格票根推导，
        # 不再额外取两张整页去追鼠标下的文字。控制器临按时仍会核实同店同格的新帧。
        self.read_issue=f"第{item.slot+1}格票根或货位"
        target=layout.button(page,frame,item,places=places)
        if (not target or not check.check() or frame is not ctx._frame or ctx.frame_epoch!=quote_epoch
                or item not in available or before.money<item.price):
            return None
        ctx.log(f"第{item.slot+1}格 · {item.name} · {item.price} 则 · 当前 {before.money} 则 · 按本格票根定位")
        book=None if self.live_only or state.get("prior_slots") else vars(ctx).get("vine_book")
        prior=book.last if book is not None else None
        if book is not None:
            # 商品只有核实到账才进入 bought。预登记保留按前未售出的图案，不计入本排已购。
            self._remember_shop(ctx,state,before.money,page,frame,places=places,pending_slot=item.slot)
            if self.blocked:
                raise RuntimeError("购买预登记未成功，停止交互")
        if not self._issue(ctx,target,book,prior,(before,item,None,pictures),identity):
            self.read_issue=f"第{item.slot+1}格临按时的货位、价格或余额"
            return None
        ctx.log(f"本局秘密线索  ·  {item.name}  ·  {item.price} 则，等待核对")
        self.verify_pending(ctx,state)
        return True

    def _issue(self,ctx,button,book,prior,store,identity):
        """购买和换货共用单次发送。只在控制器证明未发送时撤回原预登记。"""
        from modules.control import desktop
        from modules.control import screen_guard
        bound=reading.scope(ctx)
        before=ctx.delivered
        self.blocked=True
        previous=vars(ctx).get("_last_click")
        order=_Order(store,button,identity,note_block=ctx._watch.note_block)
        ctx._vine_store=(ctx._frame,button,order,ctx.focus_epoch,before)

        def keep_delivery():
            # 送达后即使控制器在松键或等待阶段报失焦，仍先保留这一单。这里只记请求，绝不算到账。
            action=vars(ctx).get("_last_click")
            if (not action or action is previous or action.before!=before or not action.sent_at
                    or action.phase!="vine_shop" or action.point!=order.point or not action.restricted
                    or not action.store_order or action.panel_key is not None
                    or action.retries or ctx.delivered!=before+1):
                return False
            if self.pending_action is not action:
                shelf,item,fee,pictures=store
                if item is not None:
                    self.pending=(shelf,item)
                    self.picks+=1
                    self.spent+=item.price
                else:
                    self.pending=Changing(shelf.money,shelf.count,fee,pictures)
                    self.spent+=fee
                    self.fees+=fee
                self.pending_action=action
            return True

        try:
            ctx.check()
            click_result.once(ctx,button.x,button.y,pending=True)
            if not keep_delivery():
                incidents.signal(ctx,"receipt",pending=True,sent_count=ctx.delivered-before)
                raise RuntimeError("商店请求未核实唯一发送，保留预登记")
            return True
        except screen_guard.NavChanged as exc:
            if keep_delivery():
                # 已按下不能使用 NavChanged 的未发重定位路径。
                raise
            if not order.diagnostic:
                order.diagnostic=f"{str(exc)[:64]} · 原图 {(time.monotonic()-ctx.last_frame):.2f} 秒"
            incidents.signal(ctx,"motion",error=exc,pending=ctx.delivered!=before)
            if not click_result.unsent(ctx,bound) or (book is not None and not book.unsent(prior)):
                raise
            # 原预登记已撤销。沿用 purchase 的同一补读预算和锁定原单，绝不换格或另领轮次。
            self.blocked=False
            return False
        except desktop.FocusChange as exc:
            incidents.signal(ctx,"blocked",error=exc,pending=ctx.delivered!=before)
            action=vars(ctx).get("_last_click")
            if keep_delivery():
                # 真实归焦由主流程核本人选择、原窗原号，再由 after_focus 复核这一笔和新画面。
                raise
            unissued=(action is previous or action and action.before==before and action.phase=="vine_shop"
                      and not (action.attempted or action.sent_at or action.uncertain or action.requested or action.retries))
            if (not unissued or ctx.delivered!=before or ctx._committing or ctx._watch.held.active
                    or ctx._watch.release_error or ctx.stop.is_set() or book is not None and not book.unsent(prior)):
                raise RuntimeError("商店操作送达状态不明，保留原记录，不再发送") from exc
            self.blocked=False
            raise
        except Exception:
            # 未知故障不撤销已送达的业务记录，外层先留证再按原异常分流。
            keep_delivery()
            raise
        finally:
            ctx._vine_store=None
            order.note_block=None
            if order.diagnostic and not self.blocked and ctx.delivered==before:
                ctx.log("桌边服务 · 临按未核实 · "+order.diagnostic)

    def _carry(self,state):
        """从本局已确认状态提取两种成长、已计入支出的换货费和当前店次数。"""
        return Carry(growth.stacks(state),growth.stacks(state,growth.FULL),self.fees,self.rolls,
                     bonus_rules.snapshot(state))

    def _cleared(self):
        """只取这一排已经结清的格号。换货后和进入下一店时 picks 均清零。"""
        return tuple(o.slot for o in self.bought[-self.picks:]) if self.picks else ()

    def _change(self,ctx,page,frame,state,before,check,*,places=None,pricing=None):
        """无合适商品时检查本页是否值得更换。每个点击前完整核验两帧，发出后只查收据。"""
        quote_epoch=ctx.frame_epoch
        identity=_shop_round(ctx,state)
        if not identity or not _store_identity(page,*identity):
            restart.fail(ctx,"wrong_view",frame=frame,expected="牌局")
        predicted=shop_budget.FIRST_PRICE+self.rolls
        if self.skip_old_change:
            ctx.log("旧店有未核实的换货，本店不重复发送")
            return False
        if pricing is None:
            pricing=self._pricing_state(page,state)
        reason=shop_budget.change_reason(pricing,before.money,self.rolls,predicted)
        if reason:
            ctx.log("本店不换货 · 按预计档位判断 · "+reason)
            return False
        ctx.check()
        if self.recheck_store is None:
            pictures=_pictures(frame,page,places=places,cleared=self._cleared())
            if any(picture is None for picture in pictures):
                self.read_issue="更换前货位 "+"/".join(str(i+1) for i,q in enumerate(pictures) if q is None)
                return None
            self.recheck_store=(before,None,pictures)
        self.read_issue="更换前各格可见状态"
        if _inventory(page,frame,before,verified=True,cleared=_vacancies(self.recheck_store[2])) is None:
            return None
        self.read_issue="更换票据或标价"
        issues=[]
        price=change_price(page,frame,before.money,issues=issues)
        if price is None:
            if _UNAFFORDABLE in issues and before.observed and click_result.unsent(ctx,check.bound):
                self.recheck_store=None
                ctx.log("本店不换货 · 实读余额低于已核价签")
                return False
            self.read_issue=issues[-1] if issues else self.read_issue
            return None
        if self.sync_price and price>=shop_budget.FIRST_PRICE:
            # 中途接手可能已经换过货。以牌面本次标价确定当前档，不倒推之前实际花费。
            self.rolls=price-shop_budget.FIRST_PRICE
            self.sync_price=False
        reason=shop_budget.change_reason(pricing,before.money,self.rolls,price)
        if reason:
            ctx.log("本店不换货 · 按实际价签判断 · "+reason)
            return False
        ctx.check()
        # 原图已确认可见货位、余额、价格及预算。与购买共用输入看护，
        # 悬停后另取新图复核同一费率、持有数和四格图案，不再重复检查三张整页。
        old=self.recheck_store[2]
        target=layout.change(page,frame)
        self.read_issue="更换入口及同店凭据"
        if not target or not check.check() or ctx._frame is not frame or ctx.frame_epoch!=quote_epoch:
            return None
        # 先使上一屏的续接记录失效。断线发生在回执之前失去的只是换货资格，绝不重放旧请求。
        book=None if self.live_only else vars(ctx).get("vine_book")
        prior=book.last if book is not None else None
        if _vacancies(old):
            ctx.log("本排已核空格 "+"、".join(str(i+1) for i in _vacancies(old))+" · 核对在售商品后刷新货架")
        if book is not None and not book.hold_change():
            self.blocked=True
            incidents.signal(ctx,"receipt",pending=True)
            raise RuntimeError("换货预登记未成功，停止交互")
        if not self._issue(ctx,target,book,prior,(before,None,price,old),identity):
            return None
        ctx.log(f"桌边更换第 {self.rolls+1} 次 · 标价 {price} 则 · 等待线索和新货架")
        self.verify_pending(ctx,state)
        return True

    def _remember_shop(self,ctx,state,money,page,frame,*,places=None,opening=False,pending_slot=None):
        """已核清单与本帧货架分开存。首排、待核与成交复用相同的持有顺序和成长来源。"""
        book=vars(ctx).get("vine_book")
        if self.live_only or state.get("prior_slots") or book is None or book.memory_only:
            return
        split=len(self.bought)-self.picks
        selected=tuple(self.bought[split:])
        cost=sum(o.price for o in selected)
        record=self._carry(state).record((money+cost,selected,tuple(self.bought[:split])))
        count=sum(o.is_knower for o in self.bought)
        marks=_shop_marks(page,frame,{item.slot for item in selected},count,places=places)
        if opening and not (marks and ctx.vine_chapter_id and ctx.vine_tier_id and ctx.vine_round):
            return
        pending=self.pending_slots if pending_slot is None else self.pending_slots|{pending_slot}
        if not book.remember(record,shop_marks=marks,pending_slots=pending,recent=state.get("recent_hands",())):
            self.blocked=True
            incidents.signal(ctx,"receipt",frame=frame,pending=True)

    def _accept_change(self,ctx,state,bill,money,page,frame):
        """只在原店核实换货余额和货架之后登记本次费用。"""
        self.delayed_change=None
        self.blocked=False
        bonus_rules.advance(state,(bonus_rules.SHOP,))
        self.rolls+=1
        self.pending_slots=frozenset()
        self.funds.settled(self._funds_key(ctx,state),bill.balance,bill.fee)
        self.picks=0
        self.shown=False
        self.exchange_seen=False
        self.swap_target=self.swap_seller=self.swap_pictures=None
        self.pending=self.pending_action=self.recheck_store=None
        self._remember_shop(ctx,state,money,page,frame)
        ctx.log(f"已核实换货 · 线索 {bill.balance} → {money} · 已记录支出 {self.spent} 则")

    def _receive_change(self,ctx,state,bill,*,resumed=False):
        """只在原店观察换货动画，时限内未核实就保留待核标记。"""
        # 仅按原收据取新图。只在同组相邻两帧间使用缺新价时的图案佐证。
        receipt=reading.Step(ctx,until=time.monotonic()+_RECEIPT_SECONDS,pending=True)
        disputes=set()
        gap_logged=False
        previous=None
        for second,frame in receipt.pairs(pause=.13):
            if not second:
                previous=None
            labels=vision.scan(frame)
            # 只在同局、同回合、已知本笔报价且未失焦时允许备查。推算不能作为换货生效的证据。
            known=self.funds.available(self._funds_key(ctx,state))
            backup=bill.balance-bill.fee if not resumed and known==bill.balance else None
            gaps=[]
            current=receipt_frame(ctx,labels,frame,backup=backup,disputes=disputes,issues=gaps)
            if current is not None and not _store_identity(labels,state.get("chapter"),state.get("round")):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                restart.fail(ctx,"receipt",frame=frame,pending=True)
            if current is not None and (current.money not in (bill.balance,bill.balance-bill.fee)
                    or current.count!=bill.count or current.capacity!=state.get("capacity",current.capacity)):
                if "换货" not in disputes:
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    ctx.log("换货回读有分歧 · 本笔改用游戏实读复核，不用备查、不再点击")
                disputes.add("换货")
                previous=None
                receipt.incomplete()
                continue
            if current is None:
                reported="成交浮字与价签重叠" in gaps
                if gaps and not gap_logged:
                    if not reported:
                        clicks.failed(ctx,"read",frame=frame,pending=True,receipt_issues="、".join(gaps))
                    ctx.log("换货已发送 · 待核"+"、".join(gaps)+"，只读原交易")
                    gap_logged=True
                    reported=True
                receipt.incomplete(reported=reported)
            if current is None or current.money!=bill.balance-bill.fee:
                previous=None
                continue
            # 每次实付后标价加一。标题、持有数、余额和新价全都吻合，直接采用原格新交易。
            # 若新价暂时漏读，连续两帧足额扣款且至少一格改变也可确认，货架会在下次决策重读。
            issues=[]
            visible=set()
            new_price=change_price(labels,frame,current.money,receipt=True,issues=issues,visible=visible)
            if _PRICE_CONFLICT in issues or new_price is not None and new_price not in (bill.fee,bill.fee+1):
                if "新换货价" not in disputes:
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    ctx.log("换货新价与原价不符 · 重新定位本行，未重发")
                disputes.add("新换货价")
                previous=None
                receipt.incomplete()
                continue
            # 实读扣款与新价齐全时无需为补证再遍历四格，旧价本身不能核销。
            pictures=None
            changed=False
            if new_price is None or new_price==bill.fee+1 and (resumed or disputes or not current.observed):
                pictures=_pictures(frame,labels,cleared=_vacancies(bill.pictures))
                # 售空格透景或旧货消失均不能证明新货到位。
                stocked=tuple(old if new is _VACANT else new for old,new in zip(bill.pictures,pictures))
                changed=all(p is not None for p in pictures) and not _same_pictures(bill.pictures,stocked)
            if (resumed or disputes) and (new_price!=bill.fee+1 or not changed):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                receipt.incomplete()
                continue
            if not current.observed and not (changed and new_price==bill.fee+1):
                previous=None
                continue
            # 原价仍在时只等动画。缺新价的补证须同组两帧实扣，且新货架相同并已发生变化。
            if new_price!=bill.fee+1:
                if new_price is not None or visible-{bill.fee+1} or not changed or not current.observed:
                    previous=None
                    continue
                if not second or previous is None or not _same_pictures(previous,pictures):
                    previous=pictures
                    continue
            if receipt.check() and self._confirmed(ctx,frame,resumed):
                self._accept_change(ctx,state,bill,current.money,labels,frame)
                if not current.observed:
                    ctx.log("原货架已换、新价已增加 · 余额暂缺，仅按已确认换货费更新局内收支")
                return
        clicks.failed(ctx,"receipt",frame=receipt.frame,pending=True)
        restart.fail(ctx,"receipt",frame=receipt.frame,pending=True,action="确认收据")

    def take_receipt_frame(self,ctx):
        """仅转交刚结清的原店完整页一次。下一次操作仍要在按下前看新画面。"""
        saved,self._receipt_frame=self._receipt_frame,None
        if not saved or self.pending is not None or self.blocked:
            return None
        scope,frame=saved
        if (ctx._frame is frame and ctx.game is scope[0] and ctx.frame_epoch==ctx.focus_epoch==scope[3]
                and reading.same_scope(ctx,scope) and vision.frame_page(frame) is not None):
            ctx.log("桌边服务 · 复用刚结清的同一张货架图，继续选货")
            return frame
        return None

    def _confirmed(self,ctx,frame,resumed):
        """原店已独立核过实际收支。切回也须由公共层注销这一次送达，确认失败只读原单。"""
        act=vars(ctx).get("_last_click")
        if (act is self.pending_action and click_result.returned(ctx,act) and act.attempted and act.restricted
                and act.store_order and act.panel_key is None
                and act.phase==ctx.phase=="vine_shop" and not (act.retries or act.finished or act.requested)
                and frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()
                and clicks.confirm(ctx,frame=frame)):
            self._receipt_frame=None if resumed else (reading.scope(ctx),frame)
            return True
        return clicks.failed(ctx,"receipt",frame=frame,pending=True)

    def verify_pending(self,ctx,state,*,resumed=False):
        """成交只核一次。三种操作均由完成入账的分支清原单，保留异常时未决的记录。"""
        from . import exchange
        try:
            if isinstance(self.pending,exchange.Sale):
                exchange.receive(self,ctx,state,self.pending,resumed=resumed)
            elif isinstance(self.pending,Changing):
                self._receive_change(ctx,state,self.pending,resumed=resumed)
            elif self.pending is not None:
                self._receive(ctx,state,*self.pending,resumed=resumed)
        except Exception as exc:
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",frame=ctx._frame,error=exc,pending=self.pending is not None)
            raise

    def _credit(self,ctx,state,before,item,current):
        """通过回读后先按购买前的空位入账，再接受现场新分母。不得按词条自行增加实占上限。"""
        build.apply(state,item)
        state["capacity"]=current.capacity
        if item.is_knower:
            entry=next((a for a in before.listings if a.slot==item.slot),None)
            if entry and "宿命" in entry.source:
                state["knowers"][-1]["locked"]=True
        self.bought.append(item)
        self.funds.settled(self._funds_key(ctx,state),before.money,item.price)
        self.blocked=False
        self.delivery=None
        self.pending=self.pending_action=self.recheck_store=None
        if self.swap_target is not None and self.swap_target==item:
            from . import exchange
            seller=self.swap_seller
            self.swap_target=self.swap_seller=self.swap_pictures=None
            self.exchange_seen=False
            exchange._evidence(ctx,"已换入",ctx._frame)
            ctx.log(f"知情者置换完成 · {seller} → {item.name} · 持有 {current.count}/{current.capacity} · 卖买分笔核清")

    def _receive(self,ctx,state,before,item,*,resumed=False):
        """仅核对原店余额、持有数和货位。超时保留待核锁。"""
        began=time.monotonic()
        receipt=reading.Step(ctx,until=began+_RECEIPT_SECONDS,pending=True)
        disputes=set()
        previous=None
        noted=set()
        # 只用于比对同一笔回读，不能替代实际持有栏。普通商品分母必须不变。
        expected_capacity=before.capacity+int(item.expands)
        family=build.LAGER[item.name][0] if not item.is_knower else None
        for second,frame in receipt.pairs(pause=.13):
            if not second:
                previous=None
            page=vision.scan(frame)
            # 拉格成交后整个商店会暂时消失，中央出现相应牌型的升级演示。
            # 这段只等同一笔，不把动画当到账，也不拿它和下一张图拼成连续两帧。
            # 初帧可能只见飞卡和闪光。已发出的拉格在离店动画内只等新画面，不能用过场代替成交。
            # 淡入时先出现标题和持有数，最后才有货架。已进升级过场后，标题单独出现仍等下一帧。
            while (family and not resumed and not page.blocking_notice()
                    and ("过场" in noted or not vine_ui.shop_heading(page))
                    and not page.has("下一回合","购买","更换","回合开始","胜利奖励","提示",
                                     "关闭","返回","确认","取消","登录","失败","退出")
                    and time.monotonic()-began<5):
                _check_resources(page)
                page.safe()
                previous=None
                if page.has(family) and page.has("级"):
                    noted.add("动画")
                if "过场" not in noted:
                    ctx.log(f"{item.name} · 等升级演示结束，货架恢复后核对原格和线索")
                    noted.add("过场")
                # 拉格动画只等到本帧距现在满 130 毫秒。两张独立凭据之间的间隔由 pairs 保留。
                pause=.13
                if frame is ctx._frame and ctx.frame_epoch==ctx.focus_epoch and ctx.last_frame:
                    pause=max(0.,pause-max(0.,time.monotonic()-ctx.last_frame))
                frame=receipt.take(pause)
                if frame is None:
                    break
                page=vision.scan(frame)
            known=self.funds.available(self._funds_key(ctx,state))
            backup=before.money-item.price if not resumed and known==before.money else None
            issues=[]
            current=(receipt_frame(ctx,page,frame,backup=backup,disputes=disputes,issues=issues)
                     if frame is not None else None)
            if current is None:
                first_miss="货架" not in noted
                reported="成交浮字与价签重叠" in issues
                if first_miss:
                    if not issues:
                        issues.append("未获得新帧" if frame is None else "货架或金额")
                    if not reported:
                        clicks.failed(ctx,"read",frame=frame,pending=True,receipt_issues="、".join(issues))
                    ctx.log(f"第{item.slot+1}格已发送 · 待核{'、'.join(issues)}，只读原交易，不再购买")
                    noted.add("货架")
                receipt.incomplete(reported=first_miss or reported)
                previous=None
                continue
            if not _store_identity(page,state.get("chapter"),state.get("round")):
                clicks.failed(ctx,"receipt",frame=frame,pending=True)
                restart.fail(ctx,"receipt",frame=frame,pending=True)
            if (current.capacity!=expected_capacity or current.money!=before.money-item.price
                    or current.count!=before.count+int(item.is_knower)):
                if item.expands and current.capacity==before.capacity and "扩容" not in noted:
                    ctx.log(f"狂热已发 · 仍读到 {current.count}/{current.capacity}，等待本格上限变化，不再购买")
                    noted.add("扩容")
                if (current.money not in (before.money,before.money-item.price)
                        or current.capacity not in (before.capacity,expected_capacity)
                        or current.count not in (before.count,before.count+int(item.is_knower))):
                    if "购买" not in disputes:
                        clicks.failed(ctx,"receipt",frame=frame,pending=True)
                        ctx.log("购买回读不一致 · 重读本店完整金额、持有数及原格，保留原请求")
                    disputes.add("购买")
                    receipt.incomplete()
                previous=None
                continue
            # 知情者价格和数量同时准确变化时，即使“暂无道具”在闪也可用第二帧确认。
            # 汽水不增加槽位，必须另看原格清空。所有购买都已经在请求前核过名称和单价。
            places=_grid(page,frame)
            empty=_empty_slot(page,frame,item.slot,places=places)
            if resumed:
                # 原商品已经送达，只核对这一次扣额。原位确空、另外三格未变、刷新价仍属本店。
                original=self.recheck_store
                if (not empty or not original or original[1]!=item
                        or not _same_pictures(original[2],_pictures(frame,page,places=places,
                                              cleared=_vacancies(original[2]),slots=set(range(PER_VISIT))-{item.slot}),
                                              sold=item.slot)
                        or change_price(page,frame,current.money,receipt=True)!=shop_budget.FIRST_PRICE+self.rolls):
                    clicks.failed(ctx,"receipt",frame=frame,pending=True)
                    receipt.incomplete()
                    continue
            # 余额缺项时必须另有售空和对应结果。买知情者看增加的持有数，买拉格看升级或两次原格售空。
            if not current.observed:
                if not empty:
                    previous=None
                    continue
                if not item.is_knower and "动画" not in noted and not (
                        second and previous is not None and not previous.observed and previous==current):
                    # 每组首帧已核原格确空。跨组、移窗或中途缺失都须重新取证。
                    previous=current
                    continue
            if receipt.check() and (empty or not disputes and item.is_knower and current.observed and previous
                                    and previous.observed and current==previous):
                if not self._confirmed(ctx,frame,resumed):
                    receipt.incomplete()
                    continue
                self._credit(ctx,state,before,item,current)
                self._remember_shop(ctx,state,current.money,page,frame,places=places)
                if not current.observed:
                    ctx.log("本格已确认售出 · 余额暂缺，仅按已确认单价更新局内收支")
                ctx.log(f"核对第{item.slot+1}格 · 知情者 {current.count}/{current.capacity} · "
                        +("原格已空" if empty else "连续两次余额及数量吻合"))
                ctx.log(f"已核对 {item.name}，本局秘密线索 {before.money} → {before.money-item.price}")
                return
            if not empty and "空格" not in noted:
                ctx.log(f"{item.name} · 已读到余额 {current.money}，等待第{item.slot+1}格清空或规定的数量回读")
                noted.add("空格")
            previous=current
        clicks.failed(ctx,"receipt",frame=receipt.frame,pending=True)
        restart.fail(ctx,"receipt",frame=receipt.frame,pending=True,action="确认收据")
