"""红藤首局指定教学。只接受牌局内的临时秘密线索，不操作普通商品、刷新、出售与行程奖励。"""
from modules.recovery import incidents, restart, retrying, clicks
from modules.vine import click_result, reading, geometry, shelf
import time

from modules.control.vision import vision
from modules.vine.strategy import vine_ui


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
        columns={i for i in (0,1) for t in page.labels if "收买" in t.text
                 and geometry.inside(t,(730+i*540,370,965+i*540,408))}
        if len(columns)!=1:
            # 不给临按或前一步确认出证，teaching_step 会把仍在的指引交给牌局原时限补读。
            return None
        return "moon" if 1 in columns else "crown"
    return None


def received(page,frame,item):
    """回读两种范围的精确剩余数字，以及印章、知情者数量和下一步教学。不会从余额单独推断成功。"""
    if not vine_ui.shop_heading(page):
        vine_ui.table_view(page)
        return False
    try:
        page=vine_ui.shop_labels(page,frame)
    except vine_ui.Moving:
        return False
    clean=vine_ui.stable_shop_content(page)
    if clean is None:
        return False
    clean.safe()
    if (clean.has("是否","消耗","行程","精力","支付","取消","领取","确定","确认","退出","放弃","解锁","重置")
            or not clean.only(("桌边服务",),(435,206,590,287))
            or not clean.only(("下一回合",),(1130,928,1273,996))):
        return False
    before,price,_=vine_ui.LESSON_ITEMS[item]
    after=str(int(before)-int(price))
    # 同票根内的余额反例不能忽略，扩大搜索区内的邻栏数字不参与本笔回读。
    shift=shelf.wallet_offset(page,frame)
    if (shift is None or any(vision.decimal_text(t.text)!=after for t in shelf.wallet_labels(page,frame))
            or not vine_ui.lesson_balance(frame,shift,after)):
        return False
    if item=="crown":
        return bool(prompt(page)=="moon" and clean.only(("知情者1/5",),(261,202,402,264)))
    if page.has("点击收买","收买「","收买『"):
        return False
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
        try:
            return self._step(ctx,page,frame,state)
        except Exception as exc:
            if not ctx.stop.is_set():
                incidents.signal(ctx,"exception",frame=ctx._frame,error=exc,pending=self.pending is not None)
            raise

    def _step(self,ctx,page,frame,state):
        ctx.check()
        if self.pending is not None:
            incidents.signal(ctx,"receipt",frame=frame,pending=True)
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
            incidents.signal(ctx,"blocked",frame=frame)
            raise RuntimeError("教学顺序重复或超过局内线索上限，未操作")
        # 只在尚未登记本次交易时重验相同的指引、按钮、币种和余额。不能靠另一商品补读成功。
        check=reading.Step(ctx)
        game,epoch,sent=ctx.game,ctx.focus_epoch,ctx.delivered
        for current in check.frames(initial=frame):
            if current is None:
                continue
            if not ctx.same_window_after_shift(game,epoch) or sent!=ctx.delivered or self.pending is not None:
                raise RuntimeError("教学窗口或操作已变，未再次购买")
            game,epoch=ctx.game,ctx.focus_epoch
            if current is not ctx._frame or ctx.frame_epoch!=epoch:
                continue
            same=page if current is frame else vision.recognized(current)
            name_now=item if current is frame else prompt(same)
            if name_now and name_now!=item:
                restart.fail(ctx,"vine_shop",frame=current)
            if not name_now:
                check.frame=current
                continue
            try:
                button=vine_ui.lesson_item(same,current,item)
                if not button:
                    continue
                verify=check.take()
                if verify is None or epoch!=ctx.focus_epoch:
                    continue
                check.frame=verify
                again=vision.recognized(verify)
                visible=prompt(again)
                if visible and visible!=item:
                    restart.fail(ctx,"vine_shop",frame=verify)
                latest=vine_ui.lesson_item(again,verify,item) if visible else None
                if not latest or latest.text!=button.text:
                    continue
                button=latest
                retrying.unchanged(ctx,verify,button,accept=lambda fresh:geometry.at_target(
                    vine_ui.lesson_item(vision.recognized(fresh),fresh,item),button.x,button.y))
                if not check.check() or epoch!=ctx.focus_epoch:
                    continue
                break
            except (vine_ui.Moving,retrying.FrameChanged,vision.TimedOverlay) as exc:
                incidents.signal(ctx,"unstable",frame=ctx._frame,error=exc,expected="牌局")
                continue
        else:
            restart.fail(ctx,"vine_shop",frame=check.frame)
        if not check.check() or epoch!=ctx.focus_epoch or sent!=ctx.delivered:
            raise RuntimeError("教学前台或操作已变，未购买")
        self.pending=item
        ctx.phase="vine_tutorial"
        # 只在本次点击期间向底层提供当前教学和额度，后续普通商店不能继承它。
        def locate(image):
            if (self.pending!=item or self.spent+price>CAP or self.last>=index
                    or not ctx.same_window_after_shift(game,epoch) or sent!=ctx.delivered):
                return None
            view=vision.recognized(image)
            if view.blocking_notice() or prompt(view)!=item:
                return None
            try:
                latest=vine_ui.lesson_item(view,image,item)
            except vine_ui.Moving as exc:
                incidents.signal(ctx,"motion",frame=image,error=exc,expected="牌局",sent_count=0)
                return None
            if not latest or latest.text!=button.text:
                return None
            if epoch!=ctx.focus_epoch:
                # 一旦移窗，前一组双帧报价已无效。重新取同一项，临按仍需经过公共看护。
                generation=ctx.frame_epoch
                fresh=retrying.observe(ctx)
                if fresh is None or ctx.frame_epoch!=generation or not ctx.same_window_after_shift(game,epoch):
                    return None
                again=vision.recognized(fresh)
                if again.blocking_notice() or prompt(again)!=item:
                    return None
                try:
                    latest=vine_ui.lesson_item(again,fresh,item)
                except vine_ui.Moving as exc:
                    incidents.signal(ctx,"motion",frame=fresh,error=exc,expected="牌局")
                    return None
                if not latest or latest.text!=button.text:
                    incidents.signal(ctx,"read",frame=fresh,expected="牌局")
                    return None
                return click_result.RecheckedPoint(fresh,latest.x,latest.y)
            return latest.x,latest.y
        ctx._lesson=self
        try:
            click_result.once(ctx,button.x,button.y,pending=True,relocate=locate)
        finally:
            ctx._lesson=None
        # 同一笔只核实到账。两帧必须来自同一轮，原有 12 秒上限包含识别时间。
        act=vars(ctx).get("_last_click")
        receipt=reading.Step(ctx,until=time.monotonic()+12,pending=True)
        matched=False
        for second,fresh in receipt.pairs(pause=.055):
            if not second:
                matched=False
            current=vision.scan(fresh).check_update()
            if current.blocking_notice() or current.has("确认购买","是否","支付","取消","行程不足"):
                clicks.failed(ctx,"blocked",frame=fresh,pending=True)
                raise RuntimeError("教学线索出现其他确认，保留本笔待核")
            try:
                shown=prompt(current)
                valid=shown!=item and received(current,fresh,item)
                if not valid and shown!=item:
                    receipt.incomplete()
            except vine_ui.Moving as exc:
                clicks.failed(ctx,"read",frame=fresh,error=exc,pending=True)
                valid=False
                receipt.incomplete()
            if second and matched and valid and receipt.check():
                if (act is not vars(ctx).get("_last_click") or not click_result.returned(ctx,act)
                        or act.before!=sent or act.phase!="vine_tutorial" or not act.attempted
                        or act.retries or act.requested or act.finished or not clicks.confirm(ctx,frame=fresh)):
                    clicks.failed(ctx,"receipt",frame=fresh,pending=True)
                    receipt.incomplete()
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
            matched=valid
        clicks.failed(ctx,"receipt",frame=receipt.frame,pending=True)
        restart.fail(ctx,"receipt",frame=receipt.frame,pending=True,action="确认收据")
