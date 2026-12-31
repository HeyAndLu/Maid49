"""只索引模块自带的玩法字段，同名或价格冲突必须回到实际页面判定。"""
from collections import Counter
from itertools import product
import unicodedata
from modules.hotel.hotel_data import table

NAMED_KINDS=('催化剂','礼宾卡','纪念品','角色协战')
OTHER_KINDS = ("入口对照", "候选队", "事件选项")

# Unicode 罗马数字Ⅰ至Ⅻ及其小写形式等可展为原拉丁字母，
# 只转换这一字符块，避免将其他兼容字符、标点或近似文字误当同一名称。
ROMAN_TRANSLATION = {
    code: unicodedata.normalize("NFKC", chr(code))
    for code in range(0x2160, 0x2180)
}
# 入口难度的数字映射，实际表仅用 I 至 VI。
ROMAN_LEVELS = ("I", "II", "III", "IV", "V", "VI")


def _normalized(value: str) -> str:
    """统一检索字符串的空白和 Unicode 罗马数字，返回保留其他文字的精确比较键。"""
    return " ".join(value.translate(ROMAN_TRANSLATION).split())


def _theme_key(theme: str) -> str:
    """统一主题的末尾「层级」字样，返回同一主题的检索键。"""
    return _normalized(theme).removesuffix("层级").rstrip()


class Catalog:
    """一次任务一个只读查询索引，外部只取得字段副本。"""
    def __init__(self):
        self._tables={kind:table(kind) for kind in (*NAMED_KINDS,*OTHER_KINDS)}

        # 名称只在加载时规范化一次。同名多形态保留原顺序，调用者取到的依然是副本。
        self._by_name = {}
        self._names = {}
        for kind in NAMED_KINDS:
            by_name = {}
            for row in self._tables[kind]:
                key = _normalized(row["名称"])
                if key:
                    by_name.setdefault(key, []).append(row)
            self._by_name[kind] = by_name
            self._names[kind] = tuple(rows[0]["名称"] for rows in by_name.values())

        # 商店的短标题可能刚好是同类长标题的前半句，如「追猎」与「追猎的印记」。
        # 只对这种名称额外读整条标题，其他商品仍走三框局部核价。三类商品须交叉比较。
        goods = {key for category in ("催化剂", "礼宾卡", "纪念品") for key in self._by_name[category]}
        self._short_titles = {text[:n] for text in goods for n in range(1, len(text)) if text[:n] in goods}

        # 预览按技能而非姓名检索。共享同一奇袭技的两种侦探形态都保留，不能覆盖其中一行。
        self._assists = {}
        for row in self._tables["角色协战"]:
            self._assists.setdefault(row["奇袭技"], []).append(row)
        self.assist_titles = frozenset(self._assists)

        # 同一事件可能有多个选择节点，必须按两个字段联合分组；
        # 不能将不同节点的选项拼成一个实际从未出现的页面。
        groups: dict[tuple[str, str], list[dict]] = {}
        for row in self._tables["事件选项"]:
            key = (row["事件号"], row["选择节点"])
            groups.setdefault(key, []).append(row)
        # 按选项数和任一实读选项缩小检索范围。原表与站点异文仅在本行互换，歧义节点分别保留。
        self._event_groups = {}
        for rows in groups.values():
            aliases = tuple(
                tuple(dict.fromkeys(filter(None, map(_normalized, (row["原表选项"], row["简中站异文"])))))
                for row in rows
            )
            for text in {label for choices in aliases for label in choices}:
                self._event_groups.setdefault((len(rows), text), []).append((rows, aliases))

    def names(self, kind: str) -> tuple[str, ...]:
        """返回指定名称表的去重名称，保留原表拼写和首次出现顺序。"""
        if kind not in NAMED_KINDS:
            raise KeyError(kind)
        return self._names[kind]

    def assists(self, title: str) -> tuple[dict, ...]:
        """返回同名奇袭技的全部角色记录副本。只匹配旅馆预览中的准确技能名。"""
        return tuple(row.copy() for row in self._assists.get(title, ()))

    def item_name(self, text, *, kind=None, expected=None):
        """只在当前种类的完整物品表中选相近名。另一个有效品名不因预期名而被改写。"""
        from modules.recovery.ocr_review import closest_text
        kinds=('催化剂','礼宾卡','纪念品')
        if (kind and kind not in kinds) or not text:
            return None
        if any(self.contains(k,text) for k in kinds):
            return text if not kind or self.contains(kind,text) else None
        names=self.names(kind) if kind else (word for k in kinds for word in self.names(k))
        return closest_text(text,names,expected=expected)

    def contains(self, kind: str, name: str) -> bool:
        """精确判断名称是否出现，用于货架定位。无需复制行，也不据此判定物品形态。"""
        return _normalized(name) in self._by_name[kind]

    def needs_full_title(self, name: str) -> bool:
        """判断短名称是否可由截断更长商品名产生。仅供确定右栏校读范围，不能判定选中。"""
        return _normalized(name) in self._short_titles

    def lookup(self, kind: str, name: str) -> tuple[dict, ...]:
        """按 kind 和 name 精确查询，返回原表中全部同名记录（无匹配时为空元组）。"""
        if kind not in NAMED_KINDS:
            raise KeyError(kind)
        return tuple(row.copy() for row in self._by_name[kind].get(_normalized(name), ()))

    def entrance(self, theme: str, level: int) -> dict | None:
        """查指定主题和数字难度的入口条件；唯一记录时返回副本，否则返回 None。"""
        if type(level) is not int or not 1 <= level <= len(ROMAN_LEVELS):
            return None

        # 入口表使用罗马数字，保留原始难度文字，仅比较正规化后的值。
        theme_key = _theme_key(theme)
        roman = ROMAN_LEVELS[level - 1]
        matches = [
            row for row in self._tables["入口对照"]
            if _theme_key(row["层级"]) == theme_key
            and _normalized(row["难度"]) == roman
        ]
        return matches[0].copy() if len(matches) == 1 else None

    def teams(self, theme: str, level: int) -> tuple[dict, ...]:
        """返回指定主题及难度表列的所有候选有序队伍，不替调用方确定队伍。"""
        if type(level) is not int or not 1 <= level <= len(ROMAN_LEVELS):
            return ()

        # 候选表用斜线列出适用的多个数字难度，逐项比较，避免子串误匹配。
        theme_key = _theme_key(theme)
        level_key = str(level)
        return tuple(
            row.copy()
            for row in self._tables["候选队"]
            if _theme_key(row["主题"]) == theme_key
            and level_key in (
                _normalized(part) for part in row["难度序数"].split("/")
            )
        )

    def event_rows(self):
        """以独立选项号取资料副本。拒绝同号不同义，不能让后一行覆盖前一行的后继和风险。"""
        records=self._tables['事件选项']
        result={r['选项号']:r.copy() for r in records}
        if len(result)!=len(records):
            raise ValueError('事件选项号重复')
        return result

    def events(self, options: tuple[str, ...]) -> tuple[tuple[dict, ...], ...]:
        """按完整选项组检索事件节点，返回所有匹配组及其原表记录。

        options 为同一现场节点可见选项文字；允许显示顺序变化，并保留
        重复选项的数量。只接受原表文字及该行明确列出的简中站异文，
        不允许只提供部分选项或额外选项。各匹配组保持原表记录顺序，
        同名选项、事件歧义和风险字段全部保留，不作安全判断。
        """
        observed = tuple(_normalized(option) for option in options)
        if not observed or not all(observed):
            return ()

        # Counter 按多重集合比较完整选项组，防止集合去重漏掉重复选项。
        target = Counter(observed)
        matches = []
        for group, aliases in self._event_groups.get((len(observed), observed[0]), ()):
            # 每行在当前组选项中只匹配一次，不按第一个名称命中就返回。
            if any(Counter(candidate) == target for candidate in product(*aliases)):
                matches.append(tuple(row.copy() for row in group))
        return tuple(matches)
