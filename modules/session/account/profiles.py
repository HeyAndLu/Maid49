"""账号记录方式、匿名槽位及本机单号的独立账本路径。"""

import re
from modules.management.resources import state_paths


PATH=state_paths.ROOT/"日常计划.sqlite3"
AUTO="自动识别"
# 单号是玩家明确选用的本机记录方式，不对应任何 UID，也不会参与匿名映射或历史账号排序。
SINGLE="本机单号"
TRACKED=(AUTO,SINGLE)
# 两个键仅用于编辑。没有角色时也能另存方案，不覆盖旧版所有账号共用的原稿。
UNASSIGNED="未选角色的草稿"
LEGACY_PLAN="升级前的常用计划"
# 前台选择、分身还原和游戏预检共用。其他入口不隐式继承今日计划的换号设置。
BOUND_READS=("energy_read","travel_read")
BOUND_JOBS=("daily_plan",*BOUND_READS)
MANUAL=("大号","小号","账号 3","账号 4","账号 5","账号 6")
PROFILES=(*TRACKED,*MANUAL)
# 自动记录只使用本机密钥生成的 128 位代号，界面显示开头八位。绝不存储 UID 原文或截图。
_ANON=re.compile(r"自动·[A-F0-9]{32}")


def mode(prefs):
    """只接受本人已保存的布尔开关。没有有效快照时不放行单号模式。"""
    return SINGLE if getattr(prefs,"recognize_uid",True) is False else AUTO


def check_mode(profile,prefs):
    """任务沿用确认时的方式。其他窗口改过开关时，不能把旧额度交给新档案。"""
    if (profile==SINGLE)!=(mode(prefs)==SINGLE):
        raise RuntimeError("账号记录方式已变化，请重新确认任务")


def owner_mode(key):
    """区分两个可执行的记录键。昵称、旧手动槽位和空值都不能成为消费归属。"""
    if type(key) is str:
        if key==SINGLE:
            return SINGLE
        if _ANON.fullmatch(key):
            return AUTO
    return None


def book_path(profile):
    """单号用独立文件，旧版仍能按原格式打开原数据库，不会把单号算作最近登录的号。"""
    if profile not in TRACKED:
        raise ValueError("账号记录方式无效")
    return state_paths.ROOT/state_paths.SINGLE_BOOK if profile==SINGLE else PATH


def _key(value,*,draft=False):
    """限定已知的三类记录键。读号失败时绝不自动降级到单号或上次账号。"""
    if type(value) is not str or not (value in MANUAL or owner_mode(value) or draft and value in (AUTO,UNASSIGNED,LEGACY_PLAN)):
        raise ValueError("请选择本机账号槽位或使用已核对的匿名编号")
    return value


def caption(key):
    """给列表返回简短本机代号，不参与数据库主键或费用判断。"""
    return _key(key,draft=True)[:11]


def verify_slot(profile,expected):
    """匿名指纹、单号和旧手动槽位只可分别在自己的记录方式下使用。"""
    if expected is None:
        return
    owner=_key(expected)
    if profile!=(owner_mode(owner) or owner):
        raise ValueError("所选账号与余项记录不符，请重新载入")
