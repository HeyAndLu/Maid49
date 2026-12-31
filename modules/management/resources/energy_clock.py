"""分账号记录最近一次精力，按国服时间显示自然恢复区间。推算只供查看，不能触发输入。"""

from contextlib import contextmanager
from dataclasses import dataclass,replace
from datetime import datetime, timedelta, timezone
import hmac
from pathlib import Path
import re
import secrets
import sqlite3
import time
import cv2
import win32crypt
import pywintypes
from modules.control.vision import vision
from modules.management.daily_plan.daily_plan import COST, Plan
from modules.management.resources import state_paths
from modules.management.energy.energy import MAX_ENERGY
from modules.daily_rewards import footprints

from modules.management.resources.readings import TICK, CASE_COST, ZONE, RESET, day, week, _amount, recovery_pair, _date, Reading, Daily, ReadBalanceAgain
from modules.session.account.profiles import PATH, AUTO, SINGLE, TRACKED, MANUAL, PROFILES, _ANON, mode, check_mode, owner_mode, book_path, _key, caption, verify_slot
from modules.session.account.uid_reader import _UID, _uid_layout, _uid_glyphs, _sunlit_uid, _field_uid, _entry_uid, _corner_uid, _uid_frame, _standard_uid, _travel_check, _hub_uid
from modules.management.resources.book import matches_leftover, Book
from modules.session.account.identity import AccountUnreadable, _AccountRead, _read_identifier, _retry_identifier, _single_owner, identify
from modules.management.resources.monthly_owner import monthly_matches, verify_monthly_return
from modules.management.resources.session import Session
from modules.recovery import incidents


def observe(ctx,value,*,pending=False,settled=False,units=1,weekly=False,source=None):
    """普通余额可交出取数时的 (frame, game, frame_epoch)。周本及原票仍独立核账。"""
    session=vars(ctx).get("energy_session")
    if type(weekly) is not bool:
        raise ValueError("周本记账标志无效")
    if weekly:
        if not isinstance(session,Session):
            incidents.signal(ctx,"receipt",pending=bool(pending or settled))
            raise RuntimeError("缺少本轮周本账号，未记录精力")
        return session.read(ctx,value,pending=pending,settled=settled,units=units,weekly=True)
    if (session is None and (pending or settled)
            and (vars(ctx).get("paid") or vars(ctx).get("_payment") is not None)):
        # 普通展示可无记录器。已发出的体力领取必须由本轮会话核实并保存，不能当作展示跳过。
        incidents.signal(ctx,"receipt",frame=vars(ctx).get("_frame"),pending=True)
        raise RuntimeError("缺少本轮体力记录，保留原领取待核")
    if session is not None:
        if source is not None:
            return session.read(ctx,value,pending=pending,settled=settled,units=units,source=source)
        # 只有双份结算需要额外传入份数，异常类型仍由会话拒绝。
        if type(units) is int and units==1:
            session.read(ctx,value,pending=pending,settled=settled)
        else:
            session.read(ctx,value,pending=pending,settled=settled,units=units)
