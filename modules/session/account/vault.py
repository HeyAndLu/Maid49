"""登录资料只在本机保存。UID 使用日常账本同一个匿名键，显示名不参与归属判断。"""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
import re
import secrets
import sqlite3
import unicodedata

import win32crypt

from modules.management.resources import state_paths
from modules.session.account import profiles

_TOKEN=re.compile(r"[0-9a-f]{32}")
_FILE=state_paths.ROOT/state_paths.ACCOUNT_FILE


@dataclass(frozen=True,repr=False)
class Account:
    """token 是随机选择号。更改登录记录或密码会换号，仅改备注不换号。"""
    token:str
    owner:str
    remark:str
    suffix:str
    label:str
    saved:bool

    @property
    def display(self):
        tail="UID ····"+self.suffix if self.suffix else "本机角色 "+self.owner[-4:]
        if self.label and self.label[-4:].isdigit() and "@" not in self.label:
            tail="手机尾号 "+self.label[-4:]+("  ·  "+tail if self.suffix else "")
        return (self.remark+"  ·  " if self.remark else "")+tail

    @property
    def route(self):
        """两处运行确认显示同一条实际登录路径，账号和密码不进入任务说明。"""
        if not self.label:
            return "仅核对当前角色 UID。填写手机号后可按登录列表切换。"
        backup="列表中没有时用此号的本机账密登录。" if self.saved else "未保存密码，仅使用已有登录记录。"
        return "角色不同时回到标题，先展开登录列表按账号选择。"+backup


def valid_token(token):
    return type(token) is str and bool(_TOKEN.fullmatch(token))


def normalize(value):
    """统一游戏与输入法的遮挡符号，保留所有实际可见的字母、数字。"""
    return re.sub(r"\s+","",unicodedata.normalize("NFKC",value)).translate(
        str.maketrans(dict.fromkeys("●•·∙⋅﹡","*"))).casefold()


def login_text(login):
    """手机号接受国家码、空格及常见分隔符。邮箱保留玩家原文，密码永不规范化。"""
    raw=login.strip()
    if "@" in raw:
        return raw
    v=re.sub(r"[-‐–—()（）]","",normalize(raw))
    return re.sub(r"^(?:\+?86|0086)(?=1[0-9]{2})","",v)


def masked(login):
    """手机号按国服一键登录的前三后四。邮箱可直接填游戏显示的掩码。"""
    v=normalize(login_text(login))
    if re.fullmatch(r"1[0-9]{10}",v):
        return v[:3]+"****"+v[-4:]
    if "*" in v:
        if re.fullmatch(r"(?:86)?1\d{2}\*+\d{4}",v) or v.count("@")==1 and all(v.split("@")):
            return v
        raise ValueError("请照游戏登录页填写遮挡号码或邮箱，也可以直接填完整手机号。")
    if v.count("@")==1 and all(v.split("@")):
        name,domain=v.split("@")
        return name[:1]+"****"+(name[-1:] if len(name)>2 else "")+"@"+domain
    if v:
        raise ValueError("请填手机号、邮箱或游戏登录列表里的遮挡格式。")
    return ""


def record_key(value):
    """列表遮挡符号的数量不表示账号身份，保留所有可见数字和邮箱字符。"""
    v=normalize(value)
    if "@" in v and "*" not in v and v.count("@")==1 and all(v.split("@")):
        v=masked(v)
    v=re.sub(r"[*]+","*",v)
    return re.sub(r"^\+?86(?=1\d{2}\*)","",v)


def _seal(token,kind,data):
    # DPAPI 只使用当前 Windows 用户。条目与用途一并绑定，列表读取不解封密码。
    plain=json.dumps(data,ensure_ascii=False,separators=(",",":")).encode("utf8")
    return win32crypt.CryptProtectData(plain,None,("Maid49/account/v1/"+token+kind).encode(),None,None,1)


def _open(token,kind,blob):
    if type(blob) is not bytes or not valid_token(token):
        raise ValueError("资料格式有变，请重新绑定。")
    plain=win32crypt.CryptUnprotectData(blob,("Maid49/account/v1/"+token+kind).encode(),None,None,1)[1]
    return json.loads(plain)


@contextmanager
def _db(write=False):
    state_paths.prepare(_FILE,write=write)
    with closing(sqlite3.connect(_FILE.as_uri()+("?mode=rwc" if write else "?mode=ro"),
                                 uri=True,timeout=.24)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if write:
            db.execute("PRAGMA secure_delete=ON")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS accounts(token TEXT PRIMARY KEY, info BLOB NOT NULL, secret BLOB)")
        with db:
            yield db


def _decode(row):
    token,blob,saved=row
    owner,remark,suffix,label=_open(token,"info",blob)
    if (profiles.owner_mode(owner)!=profiles.AUTO or any(type(x) is not str for x in (remark,suffix,label))
            or suffix and not re.fullmatch(r"[0-9]{4}",suffix)):
        raise ValueError("账号资料不完整，请重新绑定。")
    return Account(token,owner,remark,suffix,label,bool(saved))


def _rows(db):
    return tuple(_decode(r) for r in db.execute(
        "SELECT token,info,secret IS NOT NULL FROM accounts ORDER BY rowid"))


def accounts():
    """打开账号选择时读取显示信息。首次打开不建文件，也不影响不使用切号的玩家。"""
    try:
        if not _FILE.is_file():
            return ()
        with _db() as db:
            return _rows(db)
    except Exception:
        raise ValueError("无法读取本机账号资料，请在保存资料的 Windows 用户下打开。") from None


def local_profiles():
    """展开管理页只读一次账本，按角色显示历史时间和当时体力。顺序和时间都不代替游戏 UID。"""
    if not profiles.PATH.is_file():
        return {}
    from modules.management.resources.book import Book
    try:
        with closing(Book(readonly=True,profile=profiles.AUTO,nowait=True)) as book:
            return {key:entry for key,entry in book.latest() if profiles.owner_mode(key)==profiles.AUTO}
    except (ValueError,sqlite3.Error,OSError,RuntimeError):
        # 最近记录仅是免手填的来源。账本暂不可用时不阻止用户编辑已绑定账号。
        return None


def resolve_tags(tags,make_tag):
    """分身一次映射整轮临时标记，按原顺序返回。只读随机条目号，不解密登录资料。"""
    tags=tuple(tags)
    wanted=set(tags)
    if not tags or len(wanted)!=len(tags):
        raise ValueError("轮换账号重复或为空，请重新选择。")
    matches={}
    try:
        with _db() as db:
            for token, in db.execute("SELECT token FROM accounts"):
                if not valid_token(token):
                    continue
                tag=make_tag(token)
                if tag in wanted:
                    if tag in matches:
                        raise ValueError("同一标记对应多个账号，请重新选择。")
                    matches[tag]=token
    except (OSError,sqlite3.Error):
        raise ValueError("分身无法读取本机账号绑定。") from None
    if matches.keys()!=wanted:
        raise ValueError("本机绑定已变化，请刷新账号列表。")
    return tuple(matches[tag] for tag in tags)


def resolve_tag(tag,make_tag):
    return resolve_tags((tag,),make_tag)[0]


def rotation_options():
    """仅在管理页或首次打开主页读取轮换偏好。没有设置的旧版本保留单号默认行为。"""
    if not _FILE.is_file():
        return None
    try:
        with _db() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rotation_options'").fetchone():
                return None
            row=db.execute("SELECT nonce,data FROM rotation_options WHERE id=1").fetchone()
            return _open(row[0],"rotation",row[1]) if row else None
    except Exception:
        raise ValueError("账号轮换偏好无法读取，个人计划和登录资料已保留。") from None


def save_rotation_options(ordered,options):
    """选择、顺序及行为偏好一起落盘。绝不长期保存用药量和执行许可。"""
    nonce=secrets.token_hex(16)
    try:
        blob=_seal(nonce,"rotation",(ordered,options))
        with _db(True) as db:
            if {r[0] for r in db.execute("SELECT token FROM accounts")}!={k for k,_ in ordered}:
                raise _EditError("账号列表有更新，请重新打开账号管理。")
            db.execute("CREATE TABLE IF NOT EXISTS rotation_options(id INTEGER PRIMARY KEY,nonce TEXT,data BLOB)")
            db.execute("INSERT OR REPLACE INTO rotation_options VALUES(1,?,?)",(nonce,blob))
    except _EditError:
        raise
    except Exception:
        raise ValueError("无法保存轮换偏好，原设置未变。") from None


def selected(token):
    """只打开本次选择的一条记录，不因未选择账户的资料缺失或损坏影响任务。"""
    if valid_token(token):
        try:
            with _db() as db:
                row=db.execute("SELECT token,info,secret IS NOT NULL FROM accounts WHERE token=?",
                               (token,)).fetchone()
                if row:
                    return _decode(row)
        except Exception:
            raise ValueError("无法读取所选账号，请在保存资料的 Windows 用户下打开。") from None
    raise ValueError("本机账号资料已变化，请重新选择目标账号。")


def _secret(db,account):
    row=db.execute("SELECT secret FROM accounts WHERE token=?",(account.token,)).fetchone()
    if not row or not row[0]:
        raise ValueError("此账号还没有保存登录密码。")
    owner,login,password_text=_open(account.token,"secret",row[0])
    if owner!=account.owner or not login or not password_text or masked(login)!=account.label:
        raise ValueError("登录资料与所选账号不符。")
    return login_text(login),password_text


def credentials(account):
    """只用于本人按住查看或指定记录缺失时的官方登录。禁止传入日志、命令行或剪贴板。"""
    try:
        with _db() as db:
            return _secret(db,account)
    except Exception:
        raise ValueError("请在本机重新填写该账号的登录资料。") from None


def matches_login(account,visible):
    """只供密码表单核对完整登录名。对外返回布尔值，不把解封资料交给识图和日志。"""
    return normalize(login_text(visible))==normalize(credentials(account)[0])


class _EditError(ValueError):
    """只含固定文案的本地输入提示。"""


def save(*,token="",uid="",owner=None,remark="",login="",password="",forget=False):
    """UID 与本轮实读档案二选一。留空密码沿用原加密项，另选忘记密码才移除。"""
    uid=re.sub(r"^uid:?","",normalize(uid))
    remark=remark.strip()
    login=login_text(login)
    if any(not x.isprintable() for x in (remark,login,password) if x):
        raise ValueError("资料中不能包含换行或控制字符。")
    if token and (uid or owner is not None):
        raise ValueError("不能把原账号的登录资料转给另一 UID，请另行添加。")
    if not token:
        if uid:
            if owner is not None or not re.fullmatch("[0-9]{6,16}",uid):
                raise ValueError("请填写游戏画面中的数字 UID。")
            from modules.management.resources.book import Book
            with closing(Book(profile=profiles.AUTO)) as book:
                owner=book.identity(uid)
        if profiles.owner_mode(owner)!=profiles.AUTO:
            raise ValueError("请输入游戏 UID，或选择本次实读的角色。")
    if password and (forget or not login or "*" in normalize(login)):
        raise ValueError("保存密码需要完整登录账号，不能使用遮挡的号码。")
    label=masked(login)
    new=secrets.token_hex(16)
    try:
        with _db(True) as db:
            rows=_rows(db)
            old=next((a for a in rows if a.token==token),None)
            if token and not old:
                raise _EditError("资料已变化，请刷新账号列表。")
            if old:
                owner=old.owner
            suffix=old.suffix if old else uid[-4:]
            if any(a.owner==owner and a!=old for a in rows):
                raise _EditError("该 UID 已绑定，请选择原条目修改。")
            if not login and old:
                label=old.label
            if label and any(record_key(a.label)==record_key(label) and a!=old for a in rows):
                raise _EditError("这个登录记录已对应其他 UID，请核对后再保存。")
            # 仅改备注不应解密旧密码，也不让已选择的本地记录失效。
            same=bool(old and record_key(label)==record_key(old.label) and not password and not forget)
            if same:
                new=old.token
                label=old.label
            elif old and old.saved and not password and not forget:
                raise _EditError("登录账号已改变，请重新填密码或选择忘记原密码。")
            info=_seal(new,"info",(owner,remark,suffix,label))
            encrypted_login=_seal(new,"secret",(owner,login,password)) if password else None
            if same:
                db.execute("UPDATE accounts SET info=? WHERE token=?",(info,token))
            elif old:
                db.execute("UPDATE accounts SET token=?,info=?,secret=? WHERE token=?",(new,info,encrypted_login,token))
            else:
                db.execute("INSERT INTO accounts(token,info,secret) VALUES(?,?,?)",(new,info,encrypted_login))
            item=_decode(db.execute("SELECT token,info,secret IS NOT NULL FROM accounts WHERE token=?",(new,)).fetchone())
            if (item.owner!=owner or item.label!=label or item.remark!=remark
                    or item.saved!=bool(password or same and old.saved)):
                raise ValueError("账号资料保存未完成。")
            return item
    except _EditError:
        raise
    except Exception:
        raise ValueError("无法保存账号，原资料没有被替换。") from None


def target(stop,settings,expected):
    """同一执行段从不传递 UID 或登录资料，只在本机按本轮不可变的选择号查一次。"""
    if not settings.switch_id:
        return expected
    if settings.profile!=profiles.AUTO:
        raise ValueError("切换账号需要识别 UID。")
    item=getattr(stop,"_maid49_requested_account",None)
    if item is None or item.token!=settings.switch_id:
        item=selected(settings.switch_id)
        stop._maid49_requested_account=item
    if expected not in (None,item.owner) or settings.required_profile not in (None,item.owner):
        raise ValueError("当前余项或等待中的计划属于其他账号，请保留原计划。")
    return item.owner


def remove(token):
    """只移除玩家选中的本机绑定，游戏登录记录、日常记录与领取账本保持不动。"""
    try:
        with _db(True) as db:
            if not valid_token(token) or db.execute("DELETE FROM accounts WHERE token=?",(token,)).rowcount!=1:
                raise ValueError
    except Exception:
        raise ValueError("没有移除账号，请重新打开列表核对。") from None
