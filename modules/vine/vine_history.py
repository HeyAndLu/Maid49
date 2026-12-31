"""红藤构筑进度。只在用户重新选择接手并勾选普通构筑后读取，从不自动启动或重发上次指令。"""
import errno
import json
import os
from modules.management.resources import state_paths
import re
import time

from modules.recovery import incidents, retrying
from modules.vine import reading
from modules.vine.strategy import bonus_rules, build, catalog, market, gambit_rules
from modules.vine.strategy.hand_rules import BASE, valid_copies


# 日志只追加。单行上限 2 KiB，总上限 4 MiB。超限停用续局存档，继续现有牌局。
PATH=state_paths.ROOT/"竞秘进度.jsonl"
LIMIT=4*1024**2
LINE=2048
# 牌桌同一窗口的记录最多沿用 6 小时，过期或系统时间倒退都不能据此恢复。
TTL=6*3600
# 从本版开始只在核实新开局或本格式续局后记录支出。早期记录可能漏掉接手前的换货费和拉格。
# 旧行保留在原文件，不自动升级、补零或跳过最后一行去找更早的进度。
VERSION=3




def _valid_game(game):
    """仅接受正整数进程号及窗口号，避免布尔值或浮点数通过等值比较。"""
    return type(game) is list and len(game)==2 and all(type(n) is int and n>0 for n in game)


def _unique(pairs):
    """解析对象时拒绝重复键，避免后一个账号、窗口或记录种类覆盖前一个。"""
    row=dict(pairs)
    if len(row)!=len(pairs):
        raise ValueError("竞秘进度字段重复")
    return row


def _valid_record(row,owner,game,now):
    """校验归属、时效和完整支出格式。旧版即便账号相符，也不足以核定本局余量。"""
    if (type(row) is not dict or type(row.get("version")) is not int or row["version"]!=VERSION
            or row.get("owner")!=owner or not _valid_game(row.get("game")) or row["game"]!=game
            or type(row.get("when")) is not int or row["when"]<0 or not 0<=now-row["when"]<=TTL):
        return False
    common={"version","owner","game","when","kind"}
    kind=row.get("kind")
    if kind in ("end","changing"):
        return row.keys()==common
    # 购买与回合记录共用累计字段，禁止混入另一种记录的字段或额外动作指令。
    required=common|{"items","money","fees","rolls"}
    optional={"stacks","saturated","chapter","tier","round","bonus","recent"}
    if kind=="hand":
        required.update(("turn","cards"))
        optional.add("badges")
        if type(row.get("turn")) is not list:
            return False
    elif kind in ("shop","quote"):
        required.add("picks")
        optional.add("shop_marks")
        if kind=="quote":
            required.add("pending_slots")
    else:
        return False
    return required<=row.keys()<=required|optional


def _temporary_read(error):
    """只接受中断、暂忙和 Windows 共享或锁定冲突。拒绝权限、路径及容量异常。"""
    return (error.errno in (errno.EINTR,errno.EAGAIN,errno.EBUSY)
            or getattr(error,"winerror",None) in (32,33))


class Storage:
    """仅访问固定的助手目录下的一个进度文件，拒绝文件和父路径重定向。"""

    @staticmethod
    def check(*,write=False):
        """校验路径、链接和容量；检查不会新建文件。"""
        state_paths.prepare(PATH,write=write)
        if PATH.exists() and PATH.stat().st_size>LIMIT:
            raise OSError("竞秘进度文件不可用")

    def read(self):
        """读取末尾一条记录所需的上限字节，不能向前搜索其他旧局替代当前局。"""
        self.check()
        if not PATH.exists():
            return b""
        with PATH.open("rb") as stream:
            size=os.fstat(stream.fileno()).st_size
            stream.seek(max(0,size-LINE-1))
            return stream.read(LINE+1)

    def append(self,data):
        """在桌面互斥锁内写入一行并同步。写失败不会影响游戏进程。"""
        if len(data)>LINE or data.count(b"\n")!=1:
            raise ValueError("竞秘进度必须为单行")
        state_paths.append(PATH,data,LIMIT)


def _offers(rows,chapter=0):
    """把有限的四元组还原为图鉴中的商品，复查真实单价、槽位和重复知情者。"""
    if type(rows) is not list:
        raise ValueError("商品清单异常")
    goods=[]
    for row in rows:
        if not isinstance(row,list) or len(row)!=4:
            raise ValueError("条目格式不符")
        # 实机名称为互斥集。只转换旧条目名称，价格、档位和效果照原规则复核。
        if row[1]=="相冲突集":
            row=[row[0],"互斥集",*row[2:]]
        item=build.Offer(*row)
        ref=catalog.lookup(item.name)
        if not ref or ref.cost(item.trait)!=item.price:
            raise ValueError("清单与实际价格不一致")
        goods.append(item)
    # 旧档四元组无需迁移。即使末尾包含狂热，也不能倒过来给此前的满槽购买补资格。
    build.rebuild(goods,chapter)
    return tuple(goods)


def _decode(data):
    """只恢复已经识别的游戏事实。完全不接受坐标、按键、授权或调用代码。"""
    if data["kind"] in ("end","changing"):
        return None
    chapter,tier=data.get("chapter",0),data.get("tier",0)
    if (type(chapter) is not int or chapter not in (0,*gambit_rules.DECKS)
            or type(tier) is not int or not 0<=tier<=len(gambit_rules.ROUNDS)
            or chapter>1 and 0<tier<6):
        raise ValueError("牌组或包厢编号不合法")
    if "recent" in data:
        # 与 submission.play 一致，只留最近六手已结算的牌型，不能据此补写等级或成长。
        recent=data["recent"]
        if type(recent) is not list or not 1<=len(recent)<=6 or any(
                type(name) is not str or name not in BASE for name in recent):
            raise ValueError("最近出牌记录异常")
    if "round" in data:
        # 只在有明确回合时恢复刷新预算依据。缺少回合时不推测下一手的换货结果。
        turn=data["round"]
        if (data["kind"] not in ("shop","quote") or not isinstance(turn,str)
                or not re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",turn)):
            raise ValueError("货架回合格式错误")
        i,total=map(int,turn.split("/"))
        if not i<total<=24 or tier and total!=gambit_rules.ROUNDS[tier-1]:
            raise ValueError("货架不属于对应包厢")
    goods=_offers(data["items"],chapter)
    money=data["money"]
    stacks=data.get("stacks",0)
    saturated=data.get("saturated",0)
    fees=data["fees"]
    rolls=data["rolls"]
    # 旧版的四项触发次数与两项时点顺序不变，旧档没有的轮末和弃人物统计从零开始。
    raw=data.get("bonus",list(bonus_rules.EMPTY))
    # 旧六项及九项记录均保留原序。缺少孤行张数时不猜旧局已打过的牌。
    if isinstance(raw,list) and len(raw) in (6,9):
        raw=raw+list(bonus_rules.EMPTY[len(raw):])
    if not isinstance(raw,list) or len(raw)!=len(bonus_rules.EMPTY):
        raise ValueError("额外成长存档格式错误")
    carry=market.Carry(stacks,saturated,fees,rolls,tuple(raw))
    if type(money) is not int or not 0<=money<=999:
        raise ValueError("线索余额无效")
    if data["kind"] in ("shop","quote"):
        picks=data["picks"]
        if type(picks) is not int or not 0<=picks<=min(len(goods),market.PER_VISIT):
            raise ValueError("本店数量无效")
        # 刚换完货的零件记录表示新货架还没买，不能用 [-0:] 把历史都算成本屏商品。
        selected=goods[-picks:] if picks else ()
        if len({it.slot for it in selected})!=picks or sum(it.price for it in selected)>money:
            raise ValueError("本店重复货位或余额不足")
        earlier=goods[:-picks] if picks else goods
        carry.check(earlier)
        if "round" in data:
            # 第一轮结束才有首店。与牌桌相同，每个可成长回合最多七次已确认出牌。
            ceiling=(i-1)*7
            if (not bonus_rules.check_progress(carry.bonus,i-1)
                    or stacks+saturated>ceiling or carry.bonus[0]+carry.bonus[1]>ceiling
                    or carry.bonus[3]>ceiling or carry.bonus[9]>4*ceiling):
                raise ValueError("本店成长超过已完成回合可出牌次数")
        marks=data.get("shop_marks")
        if data["kind"]=="quote":
            # 预登记只有待核格号。清单、余额、成长和售空格始终停在上次已核实的状态。
            slots=data["pending_slots"]
            if (type(slots) is not list or not 1<=len(slots)<=market.PER_VISIT
                    or any(type(i) is not int or not 0<=i<market.PER_VISIT for i in slots)
                    or len(set(slots))!=len(slots) or any(o.slot in slots for o in selected)):
                raise ValueError("待核货位异常")
        elif not picks and not rolls and not (marks and chapter and tier and data.get("round")):
            raise ValueError("首排未成交快照缺少原店凭据")
        if marks is not None:
            # 四个货位后依次是本店实际持有栏。旧档允许无此字段，不能凭旧档复开购买。
            empty={item.slot for item in selected}
            if (type(marks) is not list or len(marks)!=4+sum(o.is_knower for o in goods)
                    or any(type(s) is not str or (s!="" if i in empty else not re.fullmatch("[0-9a-f]{32}",s))
                           for i,s in enumerate(marks)) or len({s for s in marks if s})<2):
                raise ValueError("货架或持有图案记录异常")
        record=money,selected,earlier
        return carry.record(record)
    if data["kind"]!="hand":
        raise ValueError("未知存档")
    number,score,target,plays,drops=data["turn"]
    if not isinstance(number,str) or not re.fullmatch(r"[1-9][0-9]?/[1-9][0-9]?",number):
        raise ValueError("回合数不合法")
    now,total=map(int,number.split("/"))
    cards=data["cards"]
    if (now>total or any(type(n) is not int for n in (score,target,plays,drops))
            or not 0<=score<target<10**8 or not 1<=plays<=7 or not 0<=drops<=7
            or type(cards) is not list or not 5<=len(cards)<=12
            or any(not isinstance(c,str) or not re.fullmatch("[23456789TJQKA][MRSF]",c) for c in cards)
            or not valid_copies(cards,chapter==6)):
        raise ValueError("牌面或次数异常")
    signs=data.get("badges",[])
    # 每格只接受 16 字节的十六进制图案摘要，未核实图标允许留空。
    if (type(signs) is not list or signs and (not 2<=len(signs)==sum(o.is_knower for o in goods)<=len(market.BADGE_ROWS)
            or any(type(s) is not str or not re.fullmatch("[0-9a-f]{32}",s) for s in signs)
            or len(set(signs))!=len(signs))):
        raise ValueError("知情者图案记录异常")
    # 即使每轮有七次出牌机会，第一轮还没有商店，当前未使用的次数也不产生加成。
    carry.check(goods)
    # 两种累计效果互斥，每手只能更新其中一个。牌桌意味着已离店，当前店刷新次数应为零。
    ceiling=max(0,(now-1)*7-plays)
    if (not bonus_rules.check_progress(carry.bonus,max(0,now-2),dealing=now>1)
            or rolls or stacks+saturated>ceiling or carry.bonus[0]+carry.bonus[1]>ceiling
            or carry.bonus[3]>ceiling or carry.bonus[9]>4*ceiling):
        raise ValueError("累计次数超过可出牌次数")
    return market.HandRecord(tuple(data["turn"]),tuple(cards),money,goods,tuple(signs),stacks,saturated,fees,chapter,carry.bonus)


class Session:
    """每局一个实例。进程号和窗口号只用于排除错误游戏，必须另行核对实际货架或手牌。"""

    def __init__(self,ctx,*,owner=None):
        """只接受与保存设置相符的记录键和原游戏窗口，两个模式的进度不能互用。"""
        self.disabled=True
        # 进度是可选的策略参考。正在发送的请求由 Visit 单独保管，不依赖文件。
        self.memory_only=True
        self.last=None
        self.candidate=None
        self.change_pending=False
        self.previous_change=False
        self.profile={}
        self.ctx=ctx
        from modules.management.resources import energy_clock
        if energy_clock.owner_mode(owner)!=energy_clock.mode(ctx.preferences):
            return
        game=[ctx.game.pid,ctx.game.hwnd]
        if not _valid_game(game):
            return
        self.owner=owner
        self.game=game
        self.file=Storage()
        self.memory_only=False
        self.disabled=False

    def _bound(self):
        """对照控制器现有绑定；一旦改绑，本实例永久停用，下一局必须重新识别。"""
        if self.disabled:
            return False
        game=[self.ctx.game.pid,self.ctx.game.hwnd]
        if (not _valid_game(game) or game!=self.game
                or any(value not in (None,self.owner) for value in (
                    vars(self.ctx).get("_menu_owner"),vars(self.ctx).get("cycle_owner"),
                    getattr(vars(self.ctx).get("ledger"),"owner",None),
                    getattr(vars(self.ctx).get("vine_focus"),"owner",None),
                    getattr(vars(self.ctx).get("energy_session"),"key",None)))):
            self.disabled=True
            self.last=self.candidate=None
            raise RuntimeError("本次红藤原窗或账号绑定发生变化，保留原进度")
        return True

    def _read_tail(self):
        """只重试系统报告的临时读冲突。缺档、格式错误、签名或路径问题不找更早记录。"""
        try:
            return self.file.read()
        except OSError as exc:
            ctx=self.ctx
            incidents.signal(ctx,"read",error=exc)
            # 写后回读只读同一个末尾，禁止重写。输入凭据仍在或已失焦时立即交还保护分支。
            if (not _temporary_read(exc) or ctx._committing or ctx.focus_pending.is_set()
                    or any(vars(ctx).get(key) is not None for key in
                           ("_hand_step","_vine_submit","_vine_store","_payment","_lesson"))):
                raise
            bound=reading.scope(ctx)
            for _ in retrying.read_rounds(ctx,deadline=reading.deadline(ctx),report=False):
                if not self._bound() or not reading.same_scope(ctx,bound):
                    raise
                try:
                    return self.file.read()
                except OSError as retry_error:
                    if not _temporary_read(retry_error):
                        raise
            raise

    def latest(self):
        """只读最后一行。同窗、有效期、类型和数值均通过才返回候选，损坏时不采纳任何历史。"""
        self.profile={}
        self.candidate=None
        self.last=None
        self.previous_change=False
        if self.change_pending:
            raise RuntimeError("本次换货还在核对中，不能重新读档")
        if not self._bound():
            reason="未启用暂存" if not getattr(self.ctx.preferences,"save_vine",False) else "本次存档不可用"
            self.ctx.log("构筑接手 · "+reason+"，仅按现场识别")
            return None
        try:
            tail=self._read_tail()
            if not tail or not tail.endswith(b"\n"):
                if tail:
                    incidents.signal(self.ctx,"unstable",error=ValueError("竞秘进度末行不完整"))
                    # 不能将新记录拼到残行后，再把末尾字节相同当成回读成功。
                    self.disabled=self.memory_only=True
                self.ctx.log("构筑接手 · 无完整末行，不查更早记录")
                return None
            raw=tail[:-1].split(b"\n")[-1]
            if not 0<len(raw)<LINE:
                raise ValueError("构筑末行长度无效")
            data=json.loads(raw.decode("utf-8"),object_pairs_hook=_unique)
            if not _valid_record(data,self.owner,self.game,int(time.time())):
                other_window=(type(data) is dict and data.get("owner")==self.owner
                              and _valid_game(data.get("game")) and data["game"]!=self.game)
                reason="原游戏进程或窗口已变" if other_window else "末行归属、时效或格式未通过"
                self.ctx.log("构筑接手 · "+reason+"，不继承旧局")
                return None
            record=_decode(data)
            # 已验证的换货中断记录与从未保存进度含义不同。只提供状态，不从存档恢复点击权限。
            self.previous_change=data["kind"]=="changing"
            if record is not None:
                self.profile={k:data[k] for k in ("chapter","tier","round") if k in data}
                if data.get("pending_slots"):
                    # 仅用于排除可能送达的格，不给缺图案的记录任何加成或选购依据。
                    self.profile["pending_slots"]=frozenset(data["pending_slots"])
                # 旧版的未发预登记与缺图案的成交记录不可区分。两者均不作恢复候选。
                if data["kind"] in ("shop","quote") and not data.get("shop_marks"):
                    self.ctx.log("构筑接手 · 末行无完整原店图案，未把预登记当作成交")
                    return None
                # 候选资料仅在调用者用眼前手牌或交易回执核对成功后采纳。
                if data.get("recent"):
                    self.profile["recent"]=tuple(data["recent"])
                if data.get("shop_marks"):
                    self.profile["shop_marks"]=tuple(data["shop_marks"])
                # 不复制旧的时间、窗口和账号。只有原局画面核准后，才可作为未发送时的回退记录。
                self.candidate=(record,{k:v for k,v in data.items() if k not in ("owner","game","when","version")})
            return record
        except OSError:
            self.disabled=self.memory_only=True
            self.ctx.log("竞秘进度文件无法核实，本轮按当前画面选购，保留原记录")
            return None
        except (ValueError,TypeError,KeyError,RecursionError) as exc:
            incidents.signal(self.ctx,"unstable",error=exc)
            self.ctx.log("构筑接手 · 末行字段未通过校验，不向前拼接记录")
            return None

    def adopt(self,record):
        """调用者核准原桌后，接纳同一个候选对象供一次预登记撤回。返回是否仍属同窗同局。"""
        if not self._bound() or not self.candidate or self.candidate[0] is not record:
            return False
        self.last=self.candidate[1]
        self.candidate=None
        return True

    def _save(self,data):
        """写之前用相同的规则验证一次，保存失败不进入付费或重试分支。"""
        if self.memory_only:
            return True
        if not self._bound():
            return False
        if data==self.last:
            return True
        try:
            _decode(data)
            now=int(time.time())
            row=dict(data,game=self.game,owner=self.owner,version=VERSION,when=now)
            if not _valid_record(row,self.owner,self.game,now):
                raise ValueError("竞秘进度记录无效")
            raw=(json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf-8")
            if len(raw)>LINE:
                raise ValueError("记录过长")
            self.file.append(raw)
            # 回读刚追加的末行，写入失败或出现交叉写入时不再使用此文件。
            tail=self._read_tail()
            if tail!=raw and not tail.endswith(b"\n"+raw):
                raise OSError("竞秘进度写入后未能回读")
            self.last=data
            self.candidate=None
            self.change_pending=data["kind"]=="changing"
            return True
        except (OSError,ValueError,TypeError,KeyError) as exc:
            # 磁盘写入在输入前或交易确认后执行，无法存档不等于游戏交易失败。
            incidents.signal(self.ctx,"unstable",error=exc,pending=False)
            self.disabled=self.memory_only=True
            self.change_pending=False
            self.ctx.log("竞秘进度未能保存，本局只在内存跟踪已发请求和成交，继续按画面选购")
            return True

    def remember(self,record,*,shop_marks=(),pending_slots=(),recent=()):
        """保存一手牌或一店进度。每店只记第一次购买前的余额和每件的实际标价。"""
        if self.disabled:
            return self.memory_only
        if isinstance(record,market.HandRecord):
            data={"kind":"hand","turn":list(record.turn),"cards":list(record.cards),"money":record.money}
            if record.badges:
                data["badges"]=list(record.badges)
            items=record.items
            carry=market.Carry(record.stacks,record.saturated,record.fees,bonus=record.bonus)
        else:
            amount,current,older,*extra=record
            progress,=extra or [0]
            carry=progress if isinstance(progress,market.Carry) else market.Carry(progress)
            data={"kind":"shop","money":amount,"picks":len(current)}
            if pending_slots:
                data.update(kind="quote",pending_slots=sorted(pending_slots))
            if shop_marks:
                data["shop_marks"]=list(shop_marks)
            items=older+current
        # 换货累计和本店次数即使为零也写入。缺项时必须拒绝恢复，不能默认成全额可用。
        data.update(fees=carry.fees,rolls=carry.rolls)
        for name,value in (("stacks",carry.stable),("saturated",carry.saturated)):
            if value or type(value) is not int:
                data[name]=value
        if carry.bonus!=bonus_rules.EMPTY:
            data["bonus"]=list(carry.bonus if any(carry.bonus[6:]) else carry.bonus[:6])
        # 只保存本局已读到的游戏条件。账号绑定、过期时间与消费授权规则不改变。
        for key,attr in (("chapter","vine_chapter_id"),("tier","vine_tier_id"),("round","vine_round")):
            value=getattr(self.ctx,attr,None)
            if value and (key!="round" or data["kind"] in ("shop","quote")):
                data[key]=value
        if recent:
            data["recent"]=list(recent)
        data["items"]=[[o.slot,o.name,o.price,o.trait] for o in items]
        return self._save(data)

    def unsent(self,prior):
        """仅在看护已证明未发送时追加先前快照。没有可归还的快照时明确作废，不删除历史。"""
        return self.end() if prior is None else self._save(prior)

    def hold_change(self):
        """更换前停用旧货架。只有核实新货架后才能保存新记录，重进期间不自动再按更换。"""
        return self._save({"kind":"changing"})

    def end(self):
        """开新局或来到结算时写失效标记。历史保留以便排错，但不可继承。"""
        return self._save({"kind":"end"})
