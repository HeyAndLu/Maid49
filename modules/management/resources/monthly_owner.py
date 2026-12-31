"""月卡前后与精力账本绑定的账号核对。"""


from modules.recovery import incidents
from modules.session.account.profiles import AUTO, SINGLE, mode
from modules.management.resources.book import Book
from modules.session.account.identity import _read_identifier, _single_owner


def monthly_matches(ctx):
    """若本轮绑定了账号，用月卡页两帧编号核对，返回是否同号。只读编号，避免月卡识别递归。"""
    from contextlib import closing
    if mode(ctx.preferences)==SINGLE:
        return _single_owner(ctx)==SINGLE
    owner=vars(ctx).get("cycle_owner")
    if owner is None:
        return True
    digits=_read_identifier(ctx,warmup=True,allow_monthly=False)
    if not digits:
        incidents.signal(ctx,"uid_blank")
        return False
    with closing(Book(readonly=True)) as book:
        matched=book.identity(digits)==owner
    if not matched:
        incidents.signal(ctx,"uid")
    return matched


def verify_monthly_return(ctx):
    """领卡返回后复核原窗口。自动模式另核对双帧编号，单号只核对原档案。"""
    if mode(ctx.preferences)==SINGLE:
        _single_owner(ctx)
        session=vars(ctx).get("energy_session")
        if session is not None:
            session._accept_owner(ctx,SINGLE)
        return True
    from contextlib import closing
    digits=_read_identifier(ctx,warmup=True,allow_monthly=False)
    if not digits:
        incidents.signal(ctx,"uid_blank")
        return False
    session=vars(ctx).get("energy_session")
    ledger_owner=getattr(vars(ctx).get("ledger"),"owner",None)
    vine_owner=getattr(vars(ctx).get("vine_book"),"owner",None)
    # 两种绑定可能同时存在。原账号一旦明确就不能被手动记录槽位、回执或另一种业务的身份覆盖。
    if session is not None and session.profile==AUTO:
        key=session.book.identity(digits)
        if any(value not in (None,key) for value in
               (session._first_key,session.key,session.expected,ledger_owner,vine_owner,vars(ctx).get("cycle_owner"))):
            incidents.signal(ctx,"uid")
            return False
        session._accept_owner(ctx,key)
    elif ledger_owner is not None or vine_owner is not None or vars(ctx).get("cycle_owner") is not None:
        # 红藤可只保存构筑、不挂精力会话。此时只用原匿名映射核实，绝不为了续接生成新映射。
        with closing(Book(readonly=True)) as book:
            key=book.identity(digits)
        if ledger_owner not in (None,key) or vine_owner not in (None,key) or vars(ctx).get("cycle_owner") not in (None,key):
            incidents.signal(ctx,"uid")
            return False
    return True
