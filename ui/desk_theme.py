"""助手的桌面主题。所有图形均在本机按尺寸绘制，不读取游戏画面或写入文件。"""
import hashlib
from io import BytesIO
import math
from pathlib import Path
import tkinter as tk
from tkinter import ttk

from PIL import Image, ImageDraw, ImageTk

# 雾蓝灰衬白色工作区。阿芙的玫瑰色领结用于主操作，红色只表示停止或需要处理的风险。
BG, PAPER, INK, DIM = "#eff3f8", "#ffffff", "#202c40", "#55667e"
ROSE, LIGHT, NAVY, RED = "#ac365d", "#fceaf1", "#202d43", "#b12332"
EDGE, QUIET, PORCELAIN = "#dce4ef", "#f3f6fa", "#fff8f6"
GOLD, DARK_TEXT, SELECTED = "#ffe0ba", "#dbe5f3", "#3e506d"
MINT, GREEN = "#e4f5ef", "#17664f"
TRACK, SLATE = "#e2e7f0", "#41618e"
JADE, AMBER, PLUM = "#217866", "#995514", "#77529a"
FONT = "Microsoft YaHei UI"
# 四倍采样只用于很小的界面元素，让 1 到 2 像素的笔画和斜角在 Windows 上保持平滑。
_SCALE = 4


def original_avatar(root,*,on_error=None):
    """窗口图标和侧栏头像共用阿芙原件，源码未放入图标时保留文字。"""
    path=Path(__file__).resolve().parent.parent/"assets"/"afu-1004.ico"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw=stream.read(254045+1)
        if hashlib.sha256(raw).hexdigest()!="e4e5f38138a5ddaba1e8054e6cf9abc516d81918b1485c7316c20a7e4f11232c":
            return None
        # 取原图标内嵌的 48×48 层，不裁切、重绘或缩放其余尺寸。
        with Image.open(BytesIO(raw)) as icon:
            avatar=ImageTk.PhotoImage(icon.ico.getimage((48,48)),master=root)
        try:
            root.iconbitmap(str(path))
            root.iconbitmap(default=str(path))
        except tk.TclError as error:
            # 部分系统不支持默认子窗图标，报告一次并保留侧栏头像。
            if on_error is not None:
                on_error(error)
        return avatar
    except (OSError,ValueError,tk.TclError) as error:
        if on_error is not None:
            on_error(error)
        return None


def _photo(root, art, width, height):
    """将界面图元按目标像素缩放到当前 Tk 解释器。引用只保留到该窗口销毁。"""
    bitmap = art.resize((width,height), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(bitmap, master=root)


def _tile(root, fill, stroke, radius, *, panel=False):
    """生成可按九块平铺的圆角底图。大面积底板增大中心区，减少 Windows 窗口重绘次数。"""
    # Tk 按像素重复中心小块。以 720×400 卡片为例，128 像素的内部贴片只需约 24 块。
    width = radius*2+(130 if panel else 74)
    height = radius*2+(130 if panel else 16)
    art = Image.new("RGBA",(width*_SCALE,height*_SCALE))
    pen = ImageDraw.Draw(art)
    pen.rounded_rectangle((0,0,width*_SCALE-1,height*_SCALE-1),radius*_SCALE,fill=fill,outline=stroke,width=_SCALE)
    return _photo(root,art,width,height)


def _symbol(root, name, color, size):
    """绘制指定用途的独立线框图标，24 单位网格对应一个图标，未知名称不猜测。"""
    unit = size*_SCALE/24
    art = Image.new("RGBA",(size*_SCALE,)*2)
    pen = ImageDraw.Draw(art)
    width = max(1,round(1.8*unit))

    def points(values):
        """把设计网格中的折点换成高分辨率整数坐标。"""
        return tuple(round(v*unit) for v in values)

    def line(*coords):
        """沿给定的坐标绘制连续线段。"""
        pen.line(points(coords),fill=color,width=width,joint="curve")

    def ring(x,y,r):
        """绘制空心圆，供头像、钟表和定位图案共用。"""
        pen.ellipse(points((x-r,y-r,x+r,y+r)),outline=color,width=width)

    def box(x,y,a,b,r=2):
        """绘制圆角框。"""
        pen.rounded_rectangle(points((x,y,a,b)),round(r*unit),outline=color,width=width)

    if name in ("checked","unchecked"):
        # 保留原生复选框的键盘与变量语义，图案右侧单独留出与文字的间距。
        active=name=="checked"
        pen.rounded_rectangle(points((1,2,20,21)),round(5*unit),fill=color if active else PAPER,
                              outline=color if active else "#8594ab",width=round(1.5*unit))
        if active:
            pen.line(points((5,11,9,15,16,8)),fill=PAPER,width=round(2.2*unit),joint="curve")
    elif name=="today":
        box(3,4,21,21,3)
        line(3,9,21,9)
        for x in (8,16):
            line(x,2,x,7)
        line(8,14,11,17,16,12)
    elif name=="accounts":
        ring(8,8,3)
        line(2,20,2,17,5,14,11,14,14,17,14,20)
        line(14,6,21,6,18,3)
        line(18,9,21,6)
        line(21,15,15,15,18,12)
        line(15,15,18,18)
    elif name=="weekly":
        line(3,3,3,21,22,21)
        line(6,14,11,9,14,12,21,5)
        line(15,5,21,5,21,11)
    elif name=="battle":
        line(7,14,18,3,21,3,21,6,10,17)
        line(4,12,12,20)
        line(8,16,3,21)
        line(2,19,5,22)
    elif name=="team":
        ring(9,8,4)
        line(2,21,2,18,5,15,13,15,16,18,16,21)
        line(15,4,18,5,19,8,18,11,16,12)
        line(18,15,21,17,22,21)
    elif name=="repeat":
        line(3,11,3,8,6,5,20,5,17,2)
        line(20,5,17,8)
        line(21,13,21,16,18,19,4,19,7,22)
        line(4,19,7,16)
    elif name=="daily":
        box(2,8,22,13,1)
        line(4,13,4,21,20,21,20,13)
        line(12,9,12,21)
        line(12,8,8,3,5,4,5,6,8,8,16,8,19,6,19,4,16,3,12,8)
    elif name=="cases":
        # 24 像素网格里的案卷和放大镜，与普通历练的交叉双剑区分。
        line(11,20,3,20,3,4,9,4,11,7,20,7,20,10)
        line(6,10,11,10)
        ring(15,15,4)
        line(18,18,22,22)
    elif name=="coffee":
        line(3,9,17,9,17,14,15,18,6,18,3,14,3,9)
        line(17,10,20,10,22,12,20,15,17,15)
        line(2,21,20,21)
        for x in (7,12):
            line(x,6,x-1,4,x,2)
    elif name=="hotel":
        # 门廊和两列窗户。侧栏与手动运行按钮共用这一图案。
        line(3,22,21,22)
        line(5,22,5,5,12,2,19,5,19,22)
        line(10,22,10,16,14,16,14,22)
        for x in (9,15):
            for y in (8,12):
                line(x-1,y,x+1,y)
    elif name=="games":
        box(3,6,15,21)
        line(8,6,9,2,21,5,18,19,15,18)
        line(9,10,12,14,9,17,6,14,9,10)
    elif name=="background":
        # 一前一后两块屏幕，区别于设置齿轮和窗口关闭操作。
        line(7,6,7,3,22,3,22,14,20,14)
        box(2,7,18,18)
        line(10,18,10,21)
        line(5,21,15,21)
    elif name=="tools":
        ring(12,12,8)
        ring(12,12,3)
        for x,y in ((0,1),(1,0),(-1,0),(0,-1)):
            line(12+x*7,12+y*7,12+x*11,12+y*11)
    elif name=="safety":
        line(12,2,20,5,20,12,18,17,12,22,6,17,4,12,4,5,12,2)
        line(8,11,11,14,16,9)
    elif name=="itinerary":
        # 带齿孔的车票只用于空闲行程，避免与闪电形精力标记混用。
        line(2,5,22,5,22,9,19,12,22,15,22,19,2,19,2,15,5,12,2,9,2,5)
        for y in (6,11,16):
            line(14,y,14,y+2)
    elif name=="time":
        ring(12,12,9)
        line(12,6,12,12,16,15)
    elif name=="refresh":
        pen.arc(points((3,3,21,21)),40,335,fill=color,width=width)
        line(20,2,21,9,14,8)
    elif name=="bolt":
        line(14,2,4,14,11,14,10,22,20,9,13,9,14,2)
    elif name=="star":
        line(12,2,15,9,22,12,15,15,12,22,9,15,2,12,9,9,12,2)
    elif name=="play":
        pen.polygon(points((6,3,21,12,6,21)),fill=color)
    elif name=="stop":
        pen.rounded_rectangle(points((4,4,20,20)),round(3*unit),fill=color)
    elif name=="log":
        box(4,3,20,21)
        for y in (8,12,16):
            line(8,y,16 if y!=16 else 13,y)
    elif name=="check":
        line(4,12,10,18,20,6)
    elif name=="add":
        line(4,12,20,12)
        line(12,4,12,20)
    else:
        raise ValueError("未定义的界面图标")
    return _photo(root,art,size,size)


def icon(parent,name,color=ROSE,size=18):
    """按主窗口复用图标。颜色和大小属于显示样式，不缓存任意用户文本。"""
    root=parent._root()
    key=(name,color,size)
    if key not in root._desk_symbols:
        root._desk_symbols[key]=_symbol(root,name,color,size)
    return root._desk_symbols[key]


def _style_image(style,root,name,colors,radius,part,*,cache=None):
    """为卡片或按钮建立可伸缩的背景。焦点、悬停、按下和禁用分别有独立样式。"""
    tiles=[]
    if cache is None:
        cache={}
    for fill,edge in colors:
        key=fill,edge,radius,part
        if key not in cache:
            cache[key]=_tile(root,fill,edge,radius,panel=part=="TFrame")
            root._desk_tiles.append(cache[key])
        tiles.append(cache[key])
    states=list(zip(("disabled","pressed","active","focus"),tiles[1:]))
    base="Desk"+name+".edge"
    # 九块拉伸的边缘无需占用文字空间。去掉默认的第二层内边距，让小窗可并排显示启动和急停。
    style.element_create(base,"image",tiles[0],*states,border=radius+1,padding=0,width=2*radius+2,
                         height=2*radius+2,sticky="nsew")
    children=[]
    if part=="TButton":
        children=[("Button.padding",{"sticky":"nsew","children":[("Button.label",{"sticky":"nsew"})]})]
    # 纯底图没有子项。Tk 将空的 children 列表解析成无效布局，需要完全省略该字段。
    options={"sticky":"nsew"}
    if children:
        options["children"]=children
    style.layout(name+"."+part,[(base,options)])


def setup(root):
    """为一个主窗口加载整套控件样式。只作用于该 Tk 解释器，完全不改 Windows 的主题。"""
    style=ttk.Style(root)
    if hasattr(root,"_desk_tiles"):
        return style
    if "clam" in style.theme_names():
        style.theme_use("clam")
    root._desk_tiles=[]
    root._desk_symbols={}
    # 同一解释器内复用相同的九宫格，尤其是各按钮共用的禁用态。
    cache={}
    for name,fill,border in (("Paper",PAPER,EDGE),("Blush",PORCELAIN,"#eedce2"),("Quiet",QUIET,QUIET)):
        _style_image(style,root,name,[(fill,border)],12,"TFrame",cache=cache)
        style.configure(name+".TFrame",background=BG)
    # 主要操作、次要操作、警告和即时导航共用按钮结构，禁用时不使用低对比度的底色叠字。
    for name,fg,normal,pressed,hover in (
            ("Primary",PAPER,ROSE,"#7f2347","#97294e"),
            ("Soft","#93274e",LIGHT,"#f3ccd9","#f8dce6"),
            ("Plain","#374c69",QUIET,"#dce5f0","#e6edf6"),
            ("Danger",RED,"#ffedef","#facacf","#ffdee2"),
            ("Glass",ROSE,PAPER,"#f8dce6",LIGHT),
            ("Safe",GREEN,MINT,"#bfe5d8","#d5efe5")):
        border="#e9ceda" if name=="Glass" else normal
        colors=[(normal,border),("#e9eef5","#e9eef5"),(pressed,pressed),(hover,hover),
                (normal,GOLD if name=="Primary" else ROSE)]
        _style_image(style,root,name,colors,8,"TButton",cache=cache)
        key=name+".TButton"
        style.configure(key,foreground=fg,background=PAPER,font=(FONT,-14,"bold"),
                        padding=(11,7),width=0,anchor="center",relief="flat",borderwidth=0)
        style.map(key,foreground=[("disabled","#69778c")])
    style.configure("Panel.TCombobox",font=(FONT,-14),padding=5,foreground=INK,
                    arrowsize=12,arrowcolor=DIM,bordercolor="#cbd6e6",lightcolor=PAPER,darkcolor=PAPER,
                    insertcolor=INK)
    # Windows 的只读组合框收起时仍保留焦点。显式覆盖主题继承的聚焦前景色，
    # 防止选中的账号、难度或票价在白底上暂时变成白字，必须移开焦点才能核实。
    style.map("Panel.TCombobox",fieldbackground=[("disabled",QUIET),("readonly",PAPER)],
              foreground=[("disabled",DIM),("readonly",INK),("focus",INK)],
              bordercolor=[("focus",ROSE),("active",SLATE)],
              selectbackground=[("readonly","focus",LIGHT),("readonly",PAPER)],
              selectforeground=[("readonly",INK)])
    style.configure("Desk.TNotebook",background=PAPER,borderwidth=0,bordercolor=PAPER,
                    lightcolor=PAPER,darkcolor=PAPER,tabmargins=(0,0,0,2))
    style.configure("Desk.TNotebook.Tab",font=(FONT,-14,"bold"),padding=(6,4),
                    background=QUIET,foreground=DIM,bordercolor=PAPER,lightcolor=PAPER,darkcolor=PAPER)
    style.map("Desk.TNotebook.Tab",background=[("selected",LIGHT),("active",BG)],
              foreground=[("selected",ROSE),("active",INK)])
    style.configure("Daily.Treeview",font=(FONT,-14),rowheight=32,background=PAPER,fieldbackground=PAPER,
                    foreground=INK,relief="flat",borderwidth=0,bordercolor=PAPER)
    style.configure("Daily.Treeview.Heading",font=(FONT,-13,"bold"),background=QUIET,foreground=DIM,
                    borderwidth=0,relief="flat",padding=(3,5))
    style.map("Daily.Treeview",background=[("selected","#f9dce7")],foreground=[("selected","#79203f")])
    style.map("Daily.Treeview.Heading",background=[("active",QUIET)],foreground=[("active",INK)])
    style.configure("Vertical.TScrollbar",gripcount=0,arrowsize=10,width=11,borderwidth=0,
                    background="#c6d1e2",troughcolor=BG,arrowcolor=DIM,lightcolor=BG,darkcolor=BG)
    style.map("Vertical.TScrollbar",background=[("active","#94a6bd")])
    root.option_add("*TCombobox*Listbox.font",(FONT,-14))
    root.option_add("*TCombobox*Listbox.selectBackground",LIGHT)
    root.option_add("*TCombobox*Listbox.selectForeground",INK)
    return style


def surface(parent,kind="Paper",*,inset=16,pady=11,gap=12,expand=False):
    """放置独立的圆角分组并返回可填充内容的内层。外层与内层分开保证窄窗口可重新排版。"""
    shell=ttk.Frame(parent,style=kind+".TFrame")
    shell.pack(fill="both" if expand else "x",expand=expand,pady=(0,gap))
    fill={"Blush":PORCELAIN,"Paper":PAPER,"Quiet":QUIET}[kind]
    body=tk.Frame(shell,bg=fill,pady=pady)
    body.pack(fill="both",expand=True,padx=inset,pady=1)
    return body


def action(parent,text,callback,*,style="Soft",symbol=None,pad=(11,7)):
    """返回支持键盘、焦点、禁用和主题状态的原生 ttk 按钮。文字仍是独立的可访问标签。"""
    item=ttk.Button(parent,text=text,command=callback,style=style+".TButton",padding=pad,
                    takefocus=True,cursor="hand2",compound="left")
    if symbol:
        color={"Primary":PAPER,"Safe":GREEN,"Danger":RED}.get(style,ROSE)
        item.configure(image=icon(parent,symbol,color,17))
    return item


def skyline(parent):
    """绘制首页右侧的小幅钟楼街景。图形与文字分栏，缩小窗口时可整体收起，不覆盖操作区。"""
    w,h=166,142
    scale=_SCALE
    art=Image.new("RGB",(w*scale,h*scale),PORCELAIN)
    draw=ImageDraw.Draw(art)

    def coords(*points):
        """将设计点换成整数像素，用于同一幅图内的屋顶、钟面和装饰线。"""
        return tuple(round(p*scale) for p in points)

    def path(color,*points,stroke=1):
        """按指定的颜色和宽度绘制连续线。"""
        draw.line(coords(*points),fill=color,width=round(scale*stroke),joint="curve")

    def fill(color,*points):
        """用单色绘制建筑轮廓。"""
        draw.polygon(coords(*points),fill=color)

    def disc(x,y,r,color,edge=None,stroke=1):
        """绘制钟面、太阳或细线圆环。"""
        draw.ellipse(coords(x-r,y-r,x+r,y+r),fill=color,outline=edge,width=round(scale*stroke))

    def glint(x,y,d):
        """填充四角星，点缀建筑之间的空隙。"""
        fill("#bc725e",x,y-d,x+d*.22,y-d*.2,x+d*.72,y,x+d*.22,y+d*.2,
             x,y+d,x-d*.22,y+d*.2,x-d*.72,y,x-d*.22,y-d*.2)

    # 暖色日轮与弧线。留出上缘供塔尖越过，底部三层街屋共用一条地平线。
    disc(87,77,56,"#fce7dc")
    disc(87,77,61,None,"#eac2ad",.8)
    disc(56,57,17,"#f7c495")
    path("#deb49b",7,68,56,68)
    path("#deb49b",21,63,45,63)
    path("#deb49b",123,51,157,51)
    for x,y,d in ((24,43,5),(38,19,3),(130,20,6),(146,68,3),(69,37,3),(11,98,4)):
        glint(x,y,d)
    # 两层坡屋顶，不同高度的窄窗和烟囱用于区分远近。
    for x,y,r in ((22,100,10),(43,86,13),(65,95,12),(111,80,12),(134,94,11),(149,105,9)):
        fill("#efc8b5",x-r,y,x,y-r-4,x+r,y,x+r,131,x-r,131)
        path("#dda58f",x-r-1,y,x,y-r-4,x+r+1,y,stroke=1.5)
        for k in (-4,3):
            path(PORCELAIN,x+k,y+4,x+k,y+13,stroke=2)
    # 钟楼的轮廓和屋顶铜饰，图案完全静态，不表达当前游戏时间。
    ink="#704653"
    shadow="#965665"
    brick="#c77d79"
    cream="#ffebcc"
    fill(ink,92,4,96,25,106,45,78,45,88,25)
    path(ink,92,2,92,30,stroke=1.4)
    disc(92,12,2.5,"#da956e")
    fill(brick,92,20,96,38,92,35,87,38)
    fill(shadow,78,45,106,45,106,127,78,127)
    fill("#b86970",81,44,102,44,102,130,81,130)
    for y in (43,49,79,83):
        path(ink,75,y,109,y,stroke=2)
    for x in (78,106):
        fill(ink,x-2,43,x,32,x+2,43)
        path(ink,x,43,x,126,stroke=1.5)
    disc(92,64,13,cream,ink,1.5)
    disc(92,64,10,None,"#ce9483",.7)
    for n in range(12):
        angle=math.pi*n/6
        path(ink,92+8*math.cos(angle),64+8*math.sin(angle),
             92+9*math.cos(angle),64+9*math.sin(angle),stroke=.8)
    path(ink,88,61,92,64,97,58,stroke=1.4)
    for x in (85,92,99):
        path(cream,x,89,x,108,stroke=2.4)
    for x,y,r in ((34,114,11),(54,103,10),(71,116,9),(112,108,11),(131,116,9)):
        fill(shadow,x-r,y,x,y-14,x+r,y,x+r,132,x-r,132)
        fill(ink,x-r-2,y,x,y-15,x+r+2,y,x+r-2,y,x,y-10,x-r+2,y)
        for k in (-3,3):
            path(cream,x+k,y+4,x+k,y+10,stroke=1.8)
    path(ink,9,132,158,132,stroke=1.2)
    path("#d7a392",30,136,144,136)
    # 前景小猫由主题色和几何图形绘制。图稿只在创建首页时生成一次，避免计时刷新反复建图。
    fur="#fffdf7"
    ear="#f6b7ad"
    plum="#503848"
    teal="#478b83"

    def oval(bounds,color,edge=None,stroke=1.35):
        """按插图设计坐标绘制圆润外形，边线宽度与钟楼保持一致。"""
        draw.ellipse(coords(*bounds),fill=color,outline=edge,width=round(scale*stroke))

    # 蓬松的尾巴和围裙落在前景，与钟面错开。
    path(plum,55,123,70,120,74,114,74,110,72,107,stroke=9)
    path(fur,55,123,70,120,74,114,74,110,72,107,stroke=5.5)
    disc(72,107,3,plum)
    oval((15,94,66,132),plum)
    oval((22,101,60,133),fur,plum)
    for x in (24,56):
        oval((x-9,121,x+9,133),fur,plum)
    # 折角耳朵、白脸和扇贝边头饰。
    for x,y,d in ((10,61,1),(68,59,-1)):
        fill(plum,x,y,x+22*d,y+14,x+3*d,y+31)
        fill(ear,x+3*d,y+6,x+17*d,y+15,x+5*d,y+25)
    oval((10,68,70,111),fur,plum,1.8)
    for x,y,r in ((21,68,6),(29,63,7),(39,61,8),(49,63,7),(57,68,6)):
        disc(x,y,r,fur,plum,1.3)
    for x,y,r in ((21,69,5),(29,65,6),(39,64,7),(49,65,6),(57,69,5)):
        disc(x,y,r,fur)
    draw.arc(coords(15,65,64,104),203,338,fill=ROSE,width=round(scale*3.4))
    # 眼睛、腮红、胡须和小小的领结让计划页保留轻松的表情。
    oval((13,92,24,97),"#ffd0bd")
    oval((55,92,66,97),"#ffd0bd")
    oval((24,82,30,91),plum)
    disc(28,84,1.2,PAPER)
    path(plum,49,89,53,86,57,89,stroke=2.1)
    fill(ROSE,37,91,43,91,40,94)
    path(plum,34,94,36,96,38,96,40,94,42,96,44,96,46,94,stroke=1.2)
    for x,d in ((15,-1),(65,1)):
        path(plum,x,90,x+d*10,88,stroke=1.2)
        path(plum,x,96,x+d*9,98,stroke=1.2)
    for x in (29,51):
        fill(teal,40,111,x,105,x,117,40,113)
    disc(40,112,4,GOLD,plum)
    glint(44,123,3)
    return _photo(parent._root(),art,w,h)
