"""国服玩家主动选定的账号密码入口。只在列表已展开且未命中后启用。"""
from dataclasses import dataclass
import cv2
import numpy as np

from modules.control.vision import position,vision
from modules.recovery import clicks,ocr_review,retrying
from modules.session.account import vault
from modules.session.account.login_list import Step,single,_key,account_value

# 使用游戏中间登录面板内实际提示文字的位置，纵向按账号、密码、登录排列，不用预设行距。
_BODY=(595,200,1325,885)
_PHONE=("请输入手机号","请输入手机号码","请输入邮箱","请输入邮箱地址","请输入账号","请输入帐号",
        "请输入账号或手机号","请输入手机号或邮箱","请输入手机或邮箱","手机号/邮箱","手机号/邮箱/用户名",
        "手机号/邮箱/账号","请输入登录账号","请输入手机/邮箱","请输入手机号/邮箱","手机号码/邮箱")
_PASSWORD=("请输入密码","请输入登录密码","输入登录密码","输入密码","请填写密码","请输入账号密码")
_METHODS=("密码登录","密码登陆","账号密码登录","帐号密码登录","使用密码登录","切换密码登录","账号密码")
_SUBMIT=("登录","登陆","立即登录","确认登录")
_REQUIRED=("验证码错误","安全验证","安全校验","需要验证","验证身份","身份验证","实名",
           "请先同意","请阅读并同意","扫码确认","验证失败","请完成验证","请拖动","滑块","人脸识别",
           "登录失败","请重试","账号异常","账号或密码","密码错误","操作频繁","风险提示","请先绑定")
_STOP="游戏需要本人确认，已保留当前页面，不重复提交。"


@dataclass(frozen=True,repr=False)
class Form:
    account:tuple
    password_point:tuple
    secret_box:tuple


def challenge(page,*,choosing=False):
    """备用方式的标签不是验证码挑战。输入验证码、扫码确认或真实验证弹窗当场交还本人。"""
    if page.has(*_REQUIRED):
        return True
    tabs=("验证码登录","短信验证码登录","使用验证码登录","切换验证码登录","验证码登陆","扫码登录")
    # 只有确实能够切换到密码登录时，才把尚未使用的短信表单当作另一种方式。
    if choosing and single(page,_METHODS,_BODY):
        tabs+=("获取验证码","发送验证码","请输入验证码","请输入短信验证码")
    return any(q.text not in tabs and any(x in q.text for x in ("验证码","短信验证","请扫码","扫码验证"))
               for q in page.labels)


def method(page):
    """在官方账号页只选明确的密码入口。短信页的验证码输入框、发送及协议均不点击。"""
    if challenge(page,choosing=True):
        raise vision.ManualNotice(_STOP)
    password_hint=single(page,_PASSWORD,_BODY)
    if password_hint and single(page,_SUBMIT,_BODY):
        return Step("form")
    button=single(page,_METHODS,_BODY)
    if button and not password_hint:
        return Step("method",(button.x,button.y))
    return None


def _who(frame,page,account,bottom):
    """仅在本次密码表单内比对账号行，返回真假。原始手机号不进入通用文字页或诊断。"""
    expected=vault.record_key(account.label)
    seen=[q.text for q in page.labels if q.y<bottom and q.confidence>vision.PAGE_SCORE
          and position.inside(q.x,q.y,_BODY) and _key(q.text)]
    if not seen:
        # 通用文字页主动过滤九位以上连续数字。只在密码框上方补读，不放开全局过滤。
        left,top,right,_=position.expand(_BODY)
        if bottom<=top:
            return False
        with ocr_review.privacy_check():
            lines,_=vision.reader()(frame[top:bottom,left:right])
            seen=[text for _,text,score in lines or () if score>vision.PAGE_SCORE and _key(text)]
    if len(seen)!=1 or _key(seen[0])!=expected:
        return False
    raw=account_value(seen[0])
    # 输入框显示完整账号时逐字比较。遮挡号码仅在与玩家保存的可见部分一致时继续。
    if raw.isdigit() and len(raw)==11 or "@" in raw and "*" not in vault.normalize(raw):
        return vault.matches_login(account,raw)
    return True


def locate(frame,page,account):
    """识别登录表单。已填写的目标账号可跳过账号输入，不覆盖页面上的其他账号。"""
    if challenge(page) or page.has("请完成安全验证","请扫码"):
        raise vision.ManualNotice(_STOP)
    pw=single(page,_PASSWORD,_BODY)
    go=single(page,_SUBMIT,_BODY)
    if not pw or not go or not pw.bounds or not pw.y<go.y:
        return None
    who=single(page,_PHONE,_BODY)
    if (who and who.y>=pw.y) or (not who and not _who(frame,page,account,pw.bounds[1])):
        return None
    # 账号和密码输入位置来自真实空白提示。按实际文字高度确定局部观测区，避开下一行。
    l,t,r,b=pw.bounds
    box=(max(0,l-14),max(0,t-9),min(1920,r+15),min(1080,b+9))
    return Form((who.x,who.y) if who else (),(pw.x,pw.y),box)


def _changed(before,after,box):
    """输入框获得焦点时可以是光标出现或占位字消失。只比较该框，忽略背后的动态标题。"""
    l,t,r,b=box
    first,second=before[t:b,l:r],after[t:b,l:r]
    if not first.size or first.shape!=second.shape:
        return False
    diff=cv2.cvtColor(cv2.absdiff(first,second),cv2.COLOR_BGR2GRAY)>34
    return bool(diff.any() and (np.max(diff.sum(axis=0))>=max(6,(b-t)//4)
                                 or int(diff.sum())>diff.size*.025))


def _entry(ctx,item,field,point,box,click,*,retried=False):
    """只在刚点击的原输入框内写一次。重读只看焦点，不重新输入已发出的文字。"""
    before=ctx._frame
    epoch=ctx.focus_epoch
    click(ctx,item,Step(field,point))
    ctx.wait(.12)
    for index,fresh in enumerate(retrying.samples(ctx,observe_only=True,deadline=ctx.end)):
        if fresh is None:
            continue
        if ctx.focus_epoch!=epoch:
            raise vision.ManualNotice("输入框焦点变化，保留当前页面。")
        if not _changed(before,fresh,box):
            # 等一次光标闪烁。只补点未获得焦点的空框，绝不重输文字或重发登录。
            if not retried and index:
                view=vision.sections(fresh,(position.expand(_BODY),))
                form=locate(fresh,view,item)
                if not form or field=="password_field" and form.account:
                    continue
                current=form.account if field=="account_field" else form.password_point
                if current and box[0]<=current[0]<box[2] and box[1]<=current[1]<box[3]:
                    if clicks.retry_once(ctx,fresh,kind="select",same_page=True,same_target=True,unchanged=True):
                        return _entry(ctx,item,field,current,box,click,retried=True)
            continue
        # 标题页、验证码和其他弹层不能沿用刚才的输入焦点。
        page=vision.sections(fresh,(position.expand(_BODY),))
        if challenge(page) or not single(page,_SUBMIT,_BODY) or page.has("一键登录","请扫码"):
            raise vision.ManualNotice(_STOP)
        if field=="password_field" and not _who(fresh,page,item,box[1]):
            continue
        if not clicks.confirm(ctx,frame=fresh):
            raise vision.ManualNotice("当前输入框的点击没有交接完成，请检查游戏。")
        ctx.fill_account_field(item,field,point,fresh,epoch)
        return
    raise vision.ManualNotice("输入框焦点暂未读清，未向其他窗口填写资料。")


def fill(ctx,item,frame,click):
    """仅供玩家的当次选择使用。已有账号时只写密码，提交后回到原有标题观察流程。"""
    if not item.saved or vars(ctx).get("_switch_form_used") or not vars(ctx).get("_switch_list_missed"):
        raise vision.ManualNotice("没有本次账号的完整登录资料，未提交。")
    ctx._switch_form_used=True
    for sample in retrying.samples(ctx,initial=frame,observe_only=True,deadline=ctx.end):
        if sample is None:
            continue
        page=vision.sections(sample,(position.expand(_BODY),))
        form=locate(sample,page,item)
        if not form:
            continue
        break
    else:
        raise vision.ManualNotice("未读清密码登录界面，未填写资料。")
    if form.account:
        q=single(page,_PHONE,_BODY)
        if not q or not q.bounds:
            raise vision.ManualNotice("未定位账号输入框。")
        l,t,r,b=q.bounds
        _entry(ctx,item,"account_field",form.account,(max(l-14,0),max(0,t-9),r+15,b+9),click)
        ctx.wait(.16)
        # 账号输入只发一次。按可见数字确认落在账号框之后，下一步才可以请求密码。
        for sample in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
            if sample is None:
                continue
            page=vision.sections(sample,(position.expand(_BODY),))
            form=locate(sample,page,item)
            if form and not form.account:
                break
        else:
            raise vision.ManualNotice("未读到刚填写的目标账号，未填写密码。")
    _entry(ctx,item,"password_field",form.password_point,form.secret_box,click)
    ctx.wait(.16)
    # 只认密码行变化与登录按钮，不读取密码内容。
    prior=ctx._frame
    for fresh in retrying.samples(ctx,observe_only=True,deadline=ctx.end):
        if fresh is None or not _changed(prior,fresh,form.secret_box):
            continue
        page=vision.sections(fresh,((585,form.secret_box[3]+1,1335,930),))
        if challenge(page):
            raise vision.ManualNotice(_STOP)
        go=single(page,_SUBMIT,_BODY)
        if go and go.y>form.password_point[1]:
            return Step("submit",(go.x,go.y))
    raise vision.ManualNotice("未确认表单已就绪，没有重复输入或提交。")
