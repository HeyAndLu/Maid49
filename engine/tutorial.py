"""红藤首局指定教学。只接受牌局内的临时秘密线索，不操作普通商品、刷新、出售与行程奖励。"""
import time

import vision
from engine import vine_ui


# 顺序与票价取自首局教学实测。总额度为 2 + 3 + 9 + 8，独立于任何账号资源和竞秘领奖。
ORDER=("seal","lager","crown","moon")
CAP=22


def _crown(item):
    """实机第三回合固定商品。蓝色默契带愉悦乘 1.5，金月带狡猾加 10，仅此教学可按顺序恢复。"""
    if item=="crown":
        return {"name":"默契之冠","id":"crown","joy":1.5}
    if item=="moon":
        return {"name":"金月之冠","id":"moon","red":10}
    raise ValueError("未知教学知情者")


def reordered(state):
    """第五回合核实换序成功后同步内存中的结算顺序。接手时只重建这组教学必选效果。"""
    current=state["knowers"]
    if current and (len(current)!=2 or {k["name"] for k in current}!={"默契之冠","金月之冠"}):
        raise RuntimeError("已记录知情者与教学组合不同，已保留原记录")
    state["knowers"]=[_crown("moon"),_crown("crown")]
    state["levels"]["双发"]=(60,4)


def prompt(page):
    """从指定教学文案和所在列识别当前一步。普通桌边服务没有引导文字，不会返回任何商品。"""
    if not vine_ui.shop_heading(page) or not page.has("下一回合"):
        return None
    if page.has("现在让我们购买火漆印章"):
        return "seal"
    if page.has("点击购买"):
        return "lager"
    if page.has("点击收买","收买「","收买『"):
        # 两枚皇冠同屏，必须按指引所在列区分。完整图文和价格稍后由 lesson_item 再核对。
        columns={int(t.x>1130) for t in page.labels if 370<t.y<408 and "收买" in t.text}
        if len(columns)!=1:
            raise RuntimeError("知情者教学指令不唯一，未操作")
        return "moon" if 1 in columns else "crown"
    return None


def received(page,frame,item):
    """回读两种范围的精确剩余数字，以及印章、知情者数量和下一步教学。不会从余额单独推断成功。"""
    if not vine_ui.shop_heading(page):
        page.safe()
        return False
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return False
    if vine_ui.shop_transition(page):
        return False
    clean=vine_ui.shop_content(page).safe()
    if (clean.has("是否","消耗","行程","精力","支付","取消","领取","确定","确认","退出","放弃","解锁","重置")
            or not clean.only(("桌边服务",),(435,206,590,287))
            or not clean.only(("下一回合",),(1130,928,1273,996))):
        return False
    before,price,_=vine_ui.LESSON_ITEMS[item]
    after=str(int(before)-int(price))
    # 在实机回执中有时全页没有余额，若存在全页读数则必须同局部完全一致。
    if (any(t.text!=after for t in page.labels if 336<t.x<394 and 41<t.y<86)
            or not vine_ui.reread(frame,[(364,65,19,14,(after,)),(364,65,17,16,(after,))])):
        return False
    if item=="crown":
        return bool(prompt(page)=="moon" and clean.only(("知情者1/5",),(261,202,402,264)))
    if not clean.only(("点击进入下一回合","进入下一回合"),(1097,827,1309,901)):
        return False
    if item=="moon":
        return bool(clean.only(("知情者2/5",),(261,202,402,264)))
    counts="火漆印章1/2" if item=="seal" else "火漆印章0/2"
    return bool(clean.only((counts,),(1510,398,1720,474)))


class Clues:
    """一次调用独有的线索额度。只认可本局强制指引，已经发送或结果存疑时不再点击。"""

    def __init__(self,enabled):
        """enabled 只接受明确的布尔选项。重建实例不会放宽余额和引导检查。"""
        if type(enabled) is not bool:
            raise ValueError("首局教学线索开关必须为布尔值")
        self.enabled=enabled
        self.spent=0
        self.last=-1
        self.pending=None

    def step(self,ctx,page,frame,state):
        """遇到教学时最多提交一次，并等到相应界面和余额连续两帧一致后才更新牌局策略。"""
        ctx.check()
        if self.pending is not None:
            raise RuntimeError("上一步教学尚未核实，未重试")
        item=prompt(page)
        if not item:
            return False
        if not self.enabled:
            raise RuntimeError("首局教学需要临时局内线索。未开启该选项，已停止，未购买")
        _,amount,name=vine_ui.LESSON_ITEMS[item]
        index=ORDER.index(item)
        price=int(amount)
        if index<=self.last or self.spent+price>CAP:
            raise RuntimeError("教学顺序重复或超过局内线索上限，未操作")
        # 只在尚未登记本次交易时重验相同的指引、按钮、币种和余额。不能靠另一商品补读成功。
        epoch,sent=ctx.focus_epoch,ctx.delivered
        for current in vision.samples(ctx,initial=frame,observe_only=True):
            if epoch!=ctx.focus_epoch or sent!=ctx.delivered or self.pending is not None:
                raise RuntimeError("教学窗口或操作已变，未再次购买")
            if current is None or current is not ctx._frame or ctx.frame_epoch!=epoch:
                continue
            same=page if current is frame else vision.recognized(current)
            name_now=prompt(same)
            if name_now and name_now!=item:
                raise RuntimeError("教学物品已经变化，未操作")
            if not name_now:
                continue
            try:
                button=vine_ui.lesson_item(same,current,item)
                if not button:
                    continue
                verify=vision.unchanged(ctx,current,button)
                again=vision.recognized(verify)
                if prompt(again)!=item or not button.near(vine_ui.lesson_item(again,verify,item)):
                    continue
                vision.unchanged(ctx,verify,button)
                break
            except (vine_ui.Moving,vision.FrameChanged,vision.TimedOverlay):
                continue
        else:
            raise RuntimeError("多次未核实教学的指定物品、线索图标、价格和余额，未操作")
        ctx.check()
        if epoch!=ctx.focus_epoch or sent!=ctx.delivered:
            raise RuntimeError("教学前台或操作已变，未购买")
        self.pending=item
        ctx.phase="vine_tutorial"
        # 只在本次点击期间向底层提供当前教学和额度，后续普通商店不能继承它。
        ctx._lesson=self
        try:
            ctx.click(button.x,button.y)
        finally:
            ctx._lesson=None
        stable=0
        epoch=ctx.focus_epoch
        deadline=time.monotonic()+12
        for _ in range(152):
            ctx.check()
            if time.monotonic()>deadline:
                break
            fresh=vision.observe(ctx)
            if fresh is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch:
                epoch=ctx.focus_epoch
                stable=0
                ctx.wait(.08)
                continue
            current=vision.scan(fresh)
            # 教学遮罩可能晚一帧消失。保留未确认状态，绝不再次发送购买。
            if prompt(current)==item:
                stable=0
            else:
                try:
                    stable=stable+1 if received(current,fresh,item) else 0
                except vine_ui.Moving:
                    stable=0
            if stable>=2:
                ctx.check()
                if epoch!=ctx.focus_epoch or ctx.focus_pending.is_set() or fresh is not ctx._frame:
                    stable=0
                    continue
                self.spent+=price
                self.last=index
                self.pending=None
                # 仅使用本次核实的升级与知情者。不把教学外或接手前的牌组假定为已升级。
                if item=="lager":
                    state["levels"]["双发"]=(60,4)
                if item in ("crown","moon"):
                    state["knowers"].append(_crown(item))
                ctx.log(f"教学 · {name} 已确认 · 本次局内线索 {self.spent}/{CAP}")
                ctx.phase="vine"
                return True
            ctx.wait(.055)
        raise RuntimeError("未确认教学道具与剩余局内线索，未重试")
