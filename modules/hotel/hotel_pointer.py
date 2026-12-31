"""独立旅馆的本机与分身指针判断，仅凭本次客户区、实时锁区与游戏操作提示认出场上状态。"""
from modules.hotel import hotel_layout as layout
from ctypes import byref, windll, wintypes
from modules.control import desktop
import win32process
from modules.combat import combat_tool
from modules.management.tools import story_skip
from modules.control import session_guard
from modules.combat import duel
from modules.hotel import hotel_vision as vision


# 常规行走界面同时显示四个键帽。后两项会在战斗时变成出招栏。
KEYS=((41,78,101,108),(1787,46,1818,76),(1814,978,1870,1010),(1819,1024,1867,1050))

def child_clip(ctx=None,*,recover=False):
    """仅在公共看护已有分身租约时复核原窗口的锁鼠区域，普通桌面由公共控制器负责。"""
    lease=session_guard.desk
    if not lease or not lease.alive() or desktop.USER.GetAsyncKeyState(18)&0x8000:
        return False
    gui=desktop.gui
    hwnd=gui.GetForegroundWindow()
    if (not hwnd or not ctx or hwnd!=ctx.game.hwnd or win32process.GetWindowThreadProcessId(hwnd)[1]!=ctx.game.pid
            or (not recover and gui.WindowFromPoint(desktop.win32api.GetCursorPos())!=hwnd)
            or gui.GetClientRect(hwnd)!=(0,0,1920,1080)):
        return False
    box=wintypes.RECT()
    if not windll.user32.GetClipCursor(byref(box)):
        return False
    x,y=gui.ClientToScreen(hwnd,(0,0))
    return (box.left-x,box.top-y,box.right-x,box.bottom-y)==(1,1,1919,1079)

# 只存当前子任务已核字形的高频笔画，不留画面、坐标之外的影像或上帧结论。每个新子任务自然重建。
def reset_controls():
    """切任务和失焦后丢弃原轮盘模板。"""
    global _FIELD,_MODE
    _FIELD=()
    _MODE=None

_FIELD=()
_MODE=None

@vision.frame_value
def health(frame):
    """白条被盾盖住或濒危仅一两列时补核生命数字。无数值和简化模式的菜单不能当作战斗。"""
    from modules.hotel.hotel_support import health_numbers,life_bar
    if life_bar(frame):
        return True
    pair=health_numbers(frame)
    return bool(pair and pair[0]>0)

@vision.frame_value
def clear_view(frame):
    """在同一张只读战斗帧只执行一次遮挡检查。新帧、可写图和失焦之后均不复用原图。"""
    return combat_tool.clear(frame)

@vision.frame_value
def moving_clear(frame):
    """持键仅查弹层、跳过与教学边框，见到疑似教学即松手，末页文字留给静止帧。"""
    from modules.control.vision import vision as common
    if frame is None or story_skip.shown(frame) or common._lesson_offset(frame) is not None:
        return False
    try:
        common.require_frame(frame)
    except common.TimedOverlay:
        return False
    return True

def controls(frame,*,quick=False):
    """本帧仍有现场操作提示才可用锁区补判。菜单、教学、加载和被遮挡的场上均不发操作。"""
    global _FIELD,_MODE
    if not (moving_clear(frame) if quick else clear_view(frame)):
        return False
    # 已从此窗口读出过完整键帽后，按现帧重比三处文字笔画。亮色地板导致一项被误读时仍可继续。
    if _FIELD and sum(duel.locate(frame,box,stamp,previous=prior) is not None
                      for box,prior,stamp in _FIELD)>=3:
        return True
    if _MODE and mode_location(frame,_MODE):
        if quick:
            # 短步中不再临时发起生命数值识别。盾遮挡时先松键，再由静止画面的原分支补读。
            from modules.hotel.hotel_support import life_bar
            return bool(life_bar(frame))
        if health(frame):
            return True
    return False if quick else read_controls(frame)

@vision.frame_value
def labels(frame):
    """返回当前画面四项按键提示的匹配结果，单帧多次验证时复用读字。"""
    keys=vision.words_at(vision.panel(frame,'键帽'),*KEYS)
    # 参考图中 Esc/B/Shift/Ctrl 四项分别 .70/.49/.80/.57。单字 B 与背包同用 .37，
    # 其余要求完整多字符。键帽只证明处于自由活动，仍须本房任务和动作各自的临按复核。
    found=[box for (word,q),name,box in zip(keys,('Esc','B','Shift','Ctrl'),KEYS)
           if word==name and q>=(.37 if name=='B' else .50)]
    if len(found)<3:
        # 重塑退场，锁区和两上角完整，下方同时读成 Shif、Ctr]。在原位换裁边，
        # 键帽只用于证明场上状态。要切换速度仍须由步态模块另读“缓行/奔跑”。
        captions=vision.words_at(vision.panel(frame,'键帽'),(1810,973,1876,1013),(1817,980,1866,1008),
                                 (1815,1019,1871,1055),(1821,1026,1866,1049),
                                 (1754,976,1816,1010),(1763,1020,1818,1052))
        fields=(('shift','shif',('冲刺',)),('ctrl','ctr]',('缓行','奔跑')))
        for n,(full,short,action) in enumerate(fields):
            box=KEYS[n+2]
            if box in found:
                continue
            spellings=[word.lower() for word,q in (keys[n+2],*captions[2*n:2*n+2]) if q>=.45]
            hint,score=captions[4+n]
            if full in spellings or (spellings.count(short)>=2 and hint in action and score>.54):
                found.append(box)
        # 唯一漏读组合仍在时，跨角完整且两处提示完整，与同帧两枚截字键帽共同证明是探索栏。
        if (len(found)==2 and KEYS[0] in found and KEYS[1] in found and keys[2][0]=='Shif'
                and keys[3][0]=='Ctr]' and min(keys[2][1],keys[3][1])>.55
                and captions[4][0]=='冲刺' and captions[5][0] in ('缓行','奔跑')
                and min(captions[4][1],captions[5][1])>.53):
            found.extend(KEYS[2:])
    return tuple(found)

def mode_sample(frame,box):
    """实测长短模式的字框只作快读和字形样本，两个参考中心都可用于后续定位。"""
    # 两种模式排版的实测文字框可能宽度不同。保留模板实际尺寸，将参考中心归回两处原型。
    x,y,r,b=box
    base=[]
    for origin in (combat_tool.MODES[0],combat_tool.MODES[2]):
        cx,cy=layout.center(origin)
        left,top=cx-(r-x)//2,cy-(b-y)//2
        candidate=(left,top,left+r-x,top+b-y)
        if layout.clip(frame,candidate)==candidate:
            base.append(candidate)
    return box,duel.detail(frame,box),tuple(base)

def mode_location(frame,sample):
    if sample:
        prior,stamp,origins=sample
        for box in origins:
            hit=duel.locate(frame,box,stamp,previous=prior)
            if hit:
                return hit

def read_controls(frame):
    """只在本帧匹配时保存键帽笔画供后续比对。某一键未识别时不采它的图形。"""
    global _FIELD,_MODE
    boxes=labels(frame)
    # 横移后 Ctrl 读为 Ctr]，其余三处仍完整。任三处必然跨越左上或右上与底栏。
    if len(boxes)>=3:
        # 模板从实测框取。下一帧以原始参考框而非上一次偏移框展开，能从 -150 直接换到 +150。
        actual=[(box,layout.shifted(box,layout.area(frame,'键帽',box))) for box in boxes]
        _FIELD=tuple((box,area,duel.detail(frame,area)) for box,area in actual if area)
        return True
    if health(frame):
        box=duel._mode_box(frame,duel.read(frame,combat_tool.MODES))
        if box:
            _MODE=mode_sample(frame,box)
            return True
    return False

def captured(frame):
    """给只读页面分流返回当前是否在场。游戏指针为可见时，必须补足子桌面与本帧键帽。"""
    return not story_skip.clickable() or child_clip(vision.controller()) and controls(frame)

def locked(ctx,frame,*,quick=False):
    """给动作校验返回原控制器的判断，分身额外要求指针在原窗、本帧和前台的锁区不变。"""
    return combat_tool.locked(ctx) or child_clip(ctx) and controls(frame,quick=quick)
