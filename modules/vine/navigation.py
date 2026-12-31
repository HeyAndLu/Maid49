"""大厅和包厢页的识别以及预览文字。"""
from modules.vine.strategy import vine_ui


def _room_title(page):
    """包厢列表左上标题可容错，需另以角色和开放行数证明目标。"""
    return vine_ui.room_title(page)


def _lobby_title(page):
    """原页标题和挑战、通关行齐全可直认大厅。左下入口只引导补读，不授权挑战。"""
    return bool(vine_ui.lobby_title(page) and page.has("挑战") and vine_ui.cleared_label(page)
                or page.has("秘密交易","红藤漫游") or page.only(("秘密交易",),(105,940,235,1015))
                or page.only(("红藤漫游",),(87,831,223,912)))


def room_text(room):
    """将实际当前档、已解锁上限、实测的绿色通关勾数量格式化，不猜测锁定原因。"""
    names=vine_ui.DIFFICULTIES
    progress=f" · 原局 {room.progress[0]}/{room.progress[1]}" if room.progress else ""
    return f"红藤秘弈 · 已选 {names[room.selected-1]} · 已开放 {room.available}/{room.total} · 已通关 {room.cleared}/{room.total}"+progress
