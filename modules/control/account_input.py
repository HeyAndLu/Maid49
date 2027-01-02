"""账号切换输入。只向当前任务核实过的国服游戏、刚聚焦的指定字段交接本机选定资料。"""
import ctypes as ct

from modules.control import input_release
from modules.control.vision import vision
from modules.recovery import clicks
from modules.session.account import vault


def _ready(ctx,account,field,point,frame,epoch):
    ctx.check()
    watch=ctx._watch
    if not watch or watch.ctx is not ctx or not ctx.writable:
        return False
    last=vars(ctx).get("_last_click")
    return bool(ctx.task_id=="preflight" and ctx.phase=="account_switch" and ctx.run_record._private_login
                and vars(ctx).get("_switch_list_missed") and vars(ctx).get("_switch_form_used")
                and account is vars(ctx).get("_switch_choice") and account.saved
                and account is getattr(ctx.stop,"_maid49_requested_account",None)
                and field in ("account_field","password_field") and not vars(ctx).get("_filled_"+field)
                and last and last.finished and last.point==point and last.phase==ctx.phase and last.game is ctx.game
                and last.epoch==epoch==ctx.focus_epoch==ctx.frame_epoch and last.before+1==ctx.delivered
                and frame is ctx._frame and not ctx.claim_attempted and not clicks.delivery_unknown(ctx)
                and not ctx._committing and not watch._result_pending() and watch.same_foreground()
                and not watch.held.active and not watch.busy() and not ctx.stop.is_set())


def write_chosen_field(ctx,account,field,point,frame,epoch):
    """调用方不能传入任意文本。每一栏只提交一次，整组 Unicode 按下、松开一起给系统，不走剪贴板。"""
    if not _ready(ctx,account,field,point,frame,epoch):
        raise vision.ManualNotice("当前输入框没有保持焦点，未填写登录资料。")
    data=events=None
    try:
        # 不把登录文字交给通用动作参数、截图、诊断、剪贴板或进程间消息。
        try:
            text=vault.credentials(account)[int(field=="password_field")]
            data=bytearray(text,"utf-16-le")
            del text
            events=(input_release.Event*len(data))()
            for i in range(0,len(data),2):
                unit=data[i]+256*data[i+1]
                # KEYEVENTF_UNICODE 和 KEYEVENTF_KEYUP。仅文本，无快捷键、回车或提交动作。
                events[i].kind=events[i+1].kind=1
                events[i].data.key=input_release.Key(0,unit,4,0,0)
                events[i+1].data.key=input_release.Key(0,unit,6,0,0)
        except Exception:
            raise vision.ManualNotice("本机账号资料不可用，请在账号管理中重新保存。") from None
        ctx._watch.verify()
        if not events or not _ready(ctx,account,field,point,frame,epoch):
            raise vision.ManualNotice("原游戏或焦点已变化，未继续填写登录资料。")
        # 此字段接下来可能已送达。即使系统只接收一部分，也不能重输或补按提交。
        setattr(ctx,"_filled_"+field,True)
        if ct.windll.user32.SendInput(len(events),ct.byref(events),ct.sizeof(input_release.Event))!=len(events):
            raise vision.ManualNotice("输入送达不完整，保留本页，不追加或提交。")
        ctx.check()
    finally:
        if events is not None:
            ct.memset(ct.addressof(events),0,ct.sizeof(events))
        if data:
            data[:]=bytes(len(data))
