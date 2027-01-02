"""国服一键登录列表。只比较玩家指定的登录号，角色 UID 和备注不能替代登录号。"""
from dataclasses import dataclass
import re

from modules.control.vision import position,vision
from modules.session.account import vault


@dataclass(frozen=True,repr=False)
class Step:
    key:str
    point:tuple|None=None


@dataclass(frozen=True,repr=False)
class Row:
    """仅用于这一帧的匹配。坐标落在文字上，远离每行右侧的删除钮。"""
    key:str
    point:tuple


def account_value(text):
    """列表和表单共用国家码、分隔符及字段名前缀的清理方式。"""
    raw=vault.normalize(text)
    return vault.login_text(re.sub(r"^(?:手机号|手机|账号|帐号)[:：]?","",raw))


def _key(text):
    """手机号可能分框，星号数量可能变化。可见的前三位和后四位必须一致。"""
    value=account_value(text)
    if "@" in value:
        if re.fullmatch(r"[^@]+@[^@]+\.[^@]+",value):
            return vault.record_key(value)
        return ""
    m=re.fullmatch(r"(1[0-9]{2})(?:[*x×✱✳]+|[0-9]{4})?([0-9]{4})",value)
    return m[1]+"*"+m[2] if m else ""


def _record_line(line):
    parts=sorted(line,key=lambda item:item.x)
    # 尾部单独成框的关闭图标既不属于号码，也不能参与计算点击中心。
    while len(parts)>1 and vault.normalize(parts[-1].text) in ("×","x","✕","✖"):
        parts.pop()
    whole=[(item,_key(item.text)) for item in parts if item.confidence>vision.PAGE_SCORE]
    hits=[Row(key,(item.x,item.y)) for item,key in whole if key]
    if hits:
        return hits[0] if len(hits)==1 else None
    if len(parts)>1 and all(q.confidence>vision.PAGE_SCORE for q in parts):
        key=_key("".join(q.text for q in parts))
        if key:
            return Row(key,((parts[0].x+parts[-1].x)//2,parts[0].y))
    return None


def _rows(page):
    """以同一行文字的实际高度分组。低分、断开的数字是缺字证据，不能当作目标不存在。"""
    bands=[]
    for i in sorted(page.labels,key=lambda line:(line.y,line.x)):
        if not position.inside(i.x,i.y,(650,327,1220,841)):
            continue
        token=vault.normalize(i.text)
        if not re.search(r"[0-9@*×]",token) or re.search(r"[\u4e00-\u9fff]",token) and not token.startswith(("手机","账号","帐号")):
            continue
        h=i.bounds[3]-i.bounds[1] if i.bounds else 26
        if not bands or abs(i.y-bands[-1][0].y)>max(8,h//2):
            bands.append([])
        bands[-1].append(i)
    rows=[]
    missing=False
    for band in bands:
        item=_record_line(band)
        if item:
            rows.append(item)
        elif any("@" in t.text or re.search(r"[0-9]{2,}",vault.normalize(t.text)) for t in band):
            missing=True
    return rows,missing


def single(page,words,region,*,alternatives=()):
    """已知区域同类按钮先认原文，缺字时使用公共模糊匹配。"""
    local=[i for i in page.labels if i.confidence>vision.PAGE_SCORE and position.inside(i.x,i.y,region)]
    hits=[i for i in local if i.text in words]
    if not hits and alternatives:
        from modules.recovery import ocr_review
        names=words+alternatives
        hits=[i for i in local if ocr_review.closest_text(i.text,names) in words]
    return hits[0] if len(hits)==1 else None


EMPTY=("暂无登录记录","无登录记录","暂无历史账号","没有登录记录","暂无账号记录")


OTHER=("登录其他账号","登录其它账号","使用其他账号登录","登录其他帐号","其他账号登录","其它账号登录","使用其他帐号登录")


def other_button(page):
    return single(page,OTHER,(667,412,1254,887),
                  alternatives=("一键登录","密码登录","验证码登录","账号登录","扫码登录","注册账号","删除账号"))


def select(page,item,previous,*,opened_at=None,retried=False):
    """先展开，按账号选实际行，收起后只看当前号和登录按钮。未展开、残字、重名均不走账密。"""
    sign=single(page,("一键登录","一键登陆"),(835,641,1085,723),
                alternatives=("登录其他账号","账号登录","密码登录","扫码登录","验证码登录"))
    other=other_button(page)
    empty=page.has(*EMPTY)
    if not (sign or other or empty or previous in ("list","row","fold","use_current")):
        return None
    if not item.label:
        raise vision.ManualNotice("请先在助手「账号管理」填写目标手机号或游戏显示的遮挡号码。")
    rows,incomplete=_rows(page)
    expected=vault.record_key(item.label)
    # 1080p 实测一键登录中心约 (960,682)，账号行 y=489，下拉箭头与账号同一行。
    # 遮住登录按钮时改用上方账号和已观测的下拉位置，列表行永远按新图定位。
    y=sign.y-193 if sign else opened_at[1] if opened_at else 489
    eligible=[r for r in rows if position.inside(*r.point,(650,y-15,1210,y+15))]
    primary=min(eligible,key=lambda r:abs(r.point[1]-y),default=None)
    anchor_y=primary.point[1] if primary else y
    expanded=[r for r in rows if r is not primary and r.point[1]>anchor_y]
    x=sign.x+256 if sign else opened_at[0] if opened_at else other.x+256 if other else None
    arrow=(x,anchor_y) if x is not None else None
    if previous=="fold" and not expanded:
        return Step("other",(other.x,other.y)) if other else None
    if previous in ("row","use_current"):
        # 选中后动画还未收完，不点其他记录，也不因这一帧漏字转去输入密码。
        if sign and not expanded and primary and primary.key==expected:
            return Step("signin",(sign.x,sign.y))
        if previous=="row" and expanded:
            hits=[r for r in expanded if r.key==expected]
            if len(hits)==1:
                return Step("row",hits[0].point)
        return None
    if expanded:
        hits=[r for r in expanded if r.key==expected]
        if len(hits)==1:
            return Step("row",hits[0].point)
        if hits or incomplete or not primary or not arrow:
            return None
        if primary.key==expected:
            # 有些版本的下拉只列出其余账号，不重复显示首行。
            return Step("use_current",arrow)
        return Step("absent",arrow)
    if empty and other:
        return Step("other",(other.x,other.y))
    # 首次展开不依赖旧号可读。两个实测按钮已确认一键页，箭头与登录按钮同面板移动。
    # 展开后必须按实际行辨认目标，不能把读不清的旧号当作列表里没有目标号。
    if (previous in ("","logout") and sign and sign.text in ("一键登录","一键登陆")
            and other and other.text in OTHER and not empty):
        return Step("list",arrow)
    if not sign or not primary or not arrow or incomplete:
        return None
    # 一条记录时下拉可能没有其他行。已实际尝试展开并补点后才沿用一致的首行。
    if previous=="list" and retried and primary.key==expected:
        return Step("signin",(sign.x,sign.y))
    return Step("list",arrow)
