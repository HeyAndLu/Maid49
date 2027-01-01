"""正式任务的单步导航与目标核对。每次仅操作当前前台游戏内已识别的控件。"""
from modules.recovery import clicks, retrying
import unicodedata
from dataclasses import replace

from modules.control.vision import position, vision
from modules.session.navigation import activity_marks, affairs
from modules.daily_rewards import passbook

# 供输入保护和进度记录使用。training 是历练页签，dismiss 是日常领取后的提示。
ACTIONS = (*affairs.ACTIONS,*passbook.ACTIONS,"coffee_map","vine_map","party_view","hero_tiers","hero_party","book_party",
           "enter","menu","todo","settings","battle","back","mode","lower","upper",
           "disconnect", "daily_back", "agenda_back", "postal", "mail_back", "square_back", "daily_pair",
           "agenda","roam","training","dismiss","supplies","preview","book_close","books","teleport","world",
           "book_walk","book_open",
           "book_enter", "book_fight", "book_map", "book_cards", "reach", "book_run",
           "reward_menu","reward_reach","reward_face","audit","book_exit",
           "roster_view","bindings","bindings_scroll","bindings_back",
           "hero_list", "hero_prepare", "hero_card", "hero_map", "hero_select",
           "hero_travel", "hero_walk", "hero_open", "hero_reach","hero_enter","hero_fight","hero_demo","hero_run","hero_full")


# 1.0.0.33 国服 1080p 图像设置顶栏，键鼠图标中心。限单步核对使用，不替用户修改任何键位。
KEYBOARD_TAB=(866,64)
# 与说明面板共用列表中部的空白滚动位。远离右列按键和右下角的重置入口。
KEYBOARD_SCROLL=(953,561)


def _tab_symbols(frame,page):
    """实测图形与相邻页签共同确认，普通叉线和快捷键边框不作为功能图标。"""
    import cv2
    import numpy as np

    # 键盘的两排键帽、右侧小鼠标，与战斗的两段刀刃、护手和断环分别取证。
    # 统一使用 1080p 顶栏实测尺寸。位置按各自基准向四方搜索，不从另一个按钮推算。
    keyboard=np.zeros((39,49),np.uint8)
    cv2.polylines(keyboard,[np.array([(36,14),(36,8),(3,8),(3,31),(26,31)])],False,240,2)
    for box in ((11,14,22,17),(27,14,29,17),(11,22,14,25),(19,22,26,25)):
        x,y,r,b=box
        cv2.rectangle(keyboard,(x,y),(r,b),240,-1)
    cv2.rectangle(keyboard,(31,17),(40,30),240,2)
    cv2.line(keyboard,(31,23),(40,23),240,1)
    cv2.line(keyboard,(35,17),(35,22),240,1)
    swords=np.zeros((41,41),np.uint8)
    for start,end in ((60,115),(150,210),(245,295)):
        cv2.ellipse(swords,(20,20),(16,16),0,start,end,225,2)
    for a,b,width in (((10,7),(29,26),3),((30,10),(24,16),3),((17,23),(10,31),3),
                      ((12,21),(19,28),2),((24,28),(30,22),2)):
        cv2.line(swords,a,b,240,width)
    gray=cv2.GaussianBlur(cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY),(5,5),1.05)
    icons=[]
    for key,template,(cx,cy) in ((True,keyboard,KEYBOARD_TAB),(False,swords,(1224,64))):
        h,w=template.shape
        l,t=cx-w//2,cy-h//2
        glyph=cv2.GaussianBlur(template,(5,5),1.05)
        match=position.find_template(gray,(l,t,l+w,t+h),glyph,min_score=.58,gap=.065)
        if match:
            x,y,score=match
            l,t=x-w//2,y-h//2
            icons.append((x,y,(l,t,l+w,t+h),key,not key))
    if len(icons)<2:
        # 有一个页签缺失时，同排的其他图案只用来证明顶栏位置，不能作为键鼠或战斗入口。
        left,top,right,bottom=position.expand((KEYBOARD_TAB[0]-64,0,1224+64,120))
        edges=cv2.Canny(gray[top:bottom,left:right],45,120)
        shapes=cv2.findContours(cv2.dilate(edges,np.ones((3,3),np.uint8)),
                                cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)[0]
        for part in shapes:
            x,y,w,h=cv2.boundingRect(part)
            if (x<=0 or y<=0 or x+w>=right-left or y+h>=bottom-top
                    or min(w,h)<15 or max(w,h)>74 or not .52<w/h<2.65):
                continue
            box=left+x,top+y,left+x+w,top+y+h
            if any(box[0]<=a.x<box[2] and box[1]<=a.y<box[3] for a in page.labels):
                continue
            icons.append((left+x+w//2,top+y+h//2,box,False,False))
    return icons


def graphics_tab(page,frame,action):
    """先核图像页选中态，再找顶栏文字或自身图形。左侧标题不提供顶栏的位移和按点。"""
    if frame is None or page.safe().dialog():
        return None
    anchor=page.only(("图像",),(65,40,200,120))
    quality=page.only(("图像质量",),(40,245,270,320))
    if not anchor or not quality or anchor.y>=quality.y:
        return None
    if action=="bindings" and not vision.clear_navigation(page).only(("设置",),(60,24,205,68)):
        return None
    name,cx,cy=("键鼠",*KEYBOARD_TAB) if action=="bindings" else ("战斗",1224,64)
    labels=[t for t in page.labels if t.text==name and position.near(t.x,t.y,cx,cy)]
    if len(labels)>1:
        return None
    if labels and labels[0].bounds and vision.PAGE_SCORE<labels[0].confidence<=1:
        return labels[0]
    measured=activity_marks.plain_label(None,(name,),(cx-52,max(0,cy-37),cx+53,cy+38),frame=frame)
    if measured and position.near(measured.x,measured.y,cx,cy):
        return measured if not labels or measured.same_detection(labels[0]) else None
    if labels:
        # 弱字只可用同一实测框的完整原文补证，不以附近另一个页签图标替代。
        return activity_marks.confirm_plain(frame,labels[0])
    # 图形入口不借用旧槽位。图像质量及其下一行仍在，才认作图像分类尚未切走。
    more=[t for t in page.labels if t.text in ("显示模式","分辨率") and t.y>quality.y
          and vision.PAGE_SCORE<t.confidence<=1 and position.inside(t.x,t.y,(40,340,270,515))]
    if not more or page.blocking_notice() or page.has("重新绑定","按下任意","操作模式","辅助化解"):
        return None
    icons=_tab_symbols(frame,page)
    key=action=="bindings"
    # 两枚图标的独立搜索区不相交。文字已认出的邻页签也可用于核对左右关系。
    own=[p for p in icons if position.near(p[0],p[1],cx,cy) and p[3 if key else 4]]
    if len(own)!=1:
        return None
    x,y,box,_,_=own[0]
    other_x=1224 if key else KEYBOARD_TAB[0]
    other_name="战斗" if key else "键鼠"
    explicit=[t for t in page.labels if t.text==other_name and t.bounds and vision.PAGE_SCORE<t.confidence<=1
              and position.near(t.x,t.y,other_x,cy)]
    opposite=[(t.x,t.y,t.bounds) for t in explicit] or [
        p[:3] for p in icons if position.near(p[0],p[1],other_x,cy) and p[4 if key else 3]]
    if len(opposite)>1:
        return None
    if opposite:
        _,_,bounds=opposite[0]
        if (key and box[2]>bounds[0] or not key and box[0]<bounds[2]):
            return None
    else:
        # 另一图案缺失时，只保留形态唯一且同栏另有至少两枚互不重叠图标的情况。
        peers=[p[2] for p in icons if p[2]!=box
               and 2*(min(box[3],p[2][3])-max(box[1],p[2][1]))>=min(box[3]-box[1],p[2][3]-p[2][1])
               and (p[2][0]>=box[2] if key else p[2][2]<=box[0])]
        if not any(a[2]<=b[0] for a in peers for b in peers):
            return None
    return vision.Label(name+"标签",x,y,min(anchor.confidence,quality.confidence),bounds=box)


def keyboard_header(page,frame=None):
    """在完整设置页识别键鼠分类。返回实测标题作为观察锚点，识别不完整时返回空。"""
    vision.clear_navigation(page)
    # 两行标题横向重叠并有实际列表时已能确认当前页。错列则另核右下角说明，不点击重置。
    title=activity_marks.plain_label(page,("设置",),(60,24,230,74),frame=frame)
    row=activity_marks.plain_label(page,("键鼠",),(60,58,230,117),frame=frame)
    if (title and row and title.y<row.y
            and (max(title.bounds[0],row.bounds[0])<min(title.bounds[2],row.bounds[2])
                 or activity_marks.plain_label(page,("重置为默认",),(1580,955,1870,1023),frame=frame))
            and sum(1 for t in page.labels if t.bounds and t.y>row.y
                    and position.inside(t.x,t.y,(42,147,480,940)))>=3
            and not page.has("重新绑定","按下任意","按下新的","请按下","是否重置")):
        return row
    return None


# 1080p 历练成功页按钮中心。再战只由连刷行内部发起，不暴露成可单独点击的命令。
RESULT_POINTS={"book_exit":vision.Label("退出历练",710,989),"book_again":vision.Label("再来一次",1224,989)}
RESULT_BOXES=((839,195,1080,261),(620,961,800,1016),(1134,961,1314,1016))


def menu_title(page,*,control=False):
    """预检已按上下两排排除重名。点击沿用该实测框，避免补识成功后再要求全图原文。"""
    from modules.session.preflight import arrival
    top,bottom=arrival._menu_rows(page)
    if not top or not bottom or control and (not top.bounds or top.sample is not None):
        return None
    return top


def roam_tab(page,frame):
    """同一待办页先用已有实测页签。遮字时只补这一栏，保留实际文字边界。"""
    region=(287,204,492,279)
    def tabs(labels):
        return [replace(t,text="城中漫游") for t in labels
                if t.bounds and t.sample is None and position.inside(t.x,t.y,region)
                and vision.tab_word(t,("城中漫游",))]
    marks=tabs(page.labels)
    if not marks and frame is not None:
        marks=tabs(vision.measured_labels(frame,region))
    if not marks or any(not marks[0].same_detection(t) for t in marks[1:]):
        return None
    return max(marks,key=lambda t:t.confidence)



def target(page, action, frame=None, *, quota=None, tier=1, ctx=None):
    """核对页面并返回唯一操作目标。只有材料连刷的入口使用本次预算 quota。"""
    from modules.dungeon import gear, material_cards
    try:
        page.check_update()
    except vision.ResourcePrompt:
        # 恢复器把此查询用作只读错误码分类。其他弹窗绝不能被识别为断网 80。
        if action=="disconnect":
            return None
        raise
    if action in (*gear.NAMES,*material_cards.NAVIGABLE):
        # 保留确切的副本名称，二次验证时不能从当前页面改用另一张同价卡。
        from modules.dungeon.repeat import supplies
        return supplies.entrance(frame,page,stage=action,tier=tier,quota=quota)
    if action in affairs.ACTIONS:
        return affairs.target(page,action,frame,ctx=ctx)
    if action in passbook.ACTIONS:
        return passbook.target(page,action,frame)
    if action == "disconnect":
        # 仅一次性恢复允许关闭实机见过的错误码 80，其余阶段仍由 Page.safe 停止。
        # 单个“确认”实测约 0.56，必须同时复核完整提示、错误码和各行位置，禁止套用其他询问。
        expected = (("提示", 608, 338, .60), ("网络波动，连接已断开，请重新登录", 960, 516, .84),
                    ("错误码:80", 960, 544, .72), ("确认", 960, 720, .55))
        labels=[]
        for word,x,y,score in expected:
            found=[t for t in page.labels if t.text.replace("：",":").replace(",", "，")==word
                   and position.near(t.x,t.y,x,y)]
            if len(found)!=1 or found[0].confidence<score:
                return None
            labels.append(found[0])
        header,message,code,accept=labels
        if (page.has("验证码","扫码","登录账号","同意","购买","支付","取消")
                or any("错误码" in t.text and t.text.replace("：",":")!="错误码:80" for t in page.labels)
                or not header.y<message.y<code.y<accept.y or not header.x<message.x
                or not accept.bounds or not message.bounds or not code.bounds
                or not message.bounds[0]<code.x<message.bounds[2]
                or not message.bounds[0]<accept.x<message.bounds[2]):
            return None
        # 原弹窗内只准四行。按实际文字的包围框检查，不借同画面其他区域的确认。
        l,t=header.bounds[:2] if header.bounds else (header.x-68,header.y-28)
        right=max(message.bounds[2],2*message.x-l)
        if any(l-24<=item.x<=right+24 and t-16<=item.y<=accept.bounds[3]+24
               and item not in labels for item in page.labels):
            return None
        return accept
    if action == "mail_back":
        # 不触碰任何附件、删除或写信按钮，只有正确的邮箱标题和空闲收件箱才允许按 Esc。
        if page.safe().mail() and not page.has("确认", "取消", "点击空白区域关闭", "是否"):
            if page.local_mail():
                return vision.Label("邮件",136,67)
            return page.only(("邮件", "雀鸟邮政", "邮箱", "邮件箱", "收件箱"), (20, 15, 480, 130))
        return None
    # 弹窗后仍可能读到列表和探索快捷键，不能沿用这些位置。
    if (action in ("menu", "agenda")
            and page.has("取消", "请确认", "确认消耗", "重新挑战", "点击空白区域关闭")):
        return None
    if action == "settings":
        return vision.settings_gear(page, frame)
    if action == "postal":
        return vision.envelope(page, frame)
    if action == "daily_back":
        # 漫游退层只依赖顶层双标题和无遮挡。任务卡、活跃和领奖进度只在本身的业务内读取。
        if (page.safe().blocking_notice()
                or page.has("确认","取消","点击空白","已获得","放弃","进入历练","挑战失败","暂停中")):
            return None
        if frame is None:
            from modules.management.energy import energy
            if not page.daily() or page.has("领取奖励"):
                return None
            header,tab=page,energy.agenda_title(page)
        else:
            from modules.session.navigation import panels
            from modules.daily_rewards import chores
            if any("领取奖励" in row.text and not (row.text=="领取奖励"
                    and any(position.near(row.x,row.y,1544,y) for y in chores.DAILY_ROWS)) for row in page.labels):
                return None
            header,tab=panels.agenda_header(frame)
        # 仅作返回键的页标，绝不把标题坐标当作点击点。
        return header.only(("待办事项",),(65,20,245,65)) if tab=="城中漫游" else None
    if action == "preview":
        from modules.dungeon.repeat import supplies
        return supplies.lens(frame, page)
    if action=="book_close" and activity_marks.plain_label(page,("道具详情",),(450,210,640,280),frame=frame):
        # 只按 Esc 离开材料说明，不操作下方思绪兑换或来源链接。
        return activity_marks.plain_label(page,("《万物研究》精通篇",),(820,275,1115,349),frame=frame)
    if action == "books":
        from modules.dungeon.repeat import supplies
        return supplies.books(frame, page, quota=quota)
    if action=="agenda_back":
        # 不能以常驻历练页签冒充当前页名。返回只接受真正的左上两行标题。
        from modules.management.energy import energy
        if ((title:=page.safe().only(("待办事项",),(65,20,245,65))) and not page.has(
                "确认","取消","放弃","点击空白区域关闭","领取奖励","进入历练","已获得")
                and energy.agenda_title(page)=="历练"):
            return title
        return None
    if action in RESULT_POINTS:
        from modules.dungeon.repeat import supplies
        return supplies.result_button(frame,page,action)
    if action == "hero_enter":
        from modules.dungeon import hero
        from modules.dungeon.repeat import supplies
        return supplies.entrance(frame,page,stage=hero.NAME,tier=tier,quota=quota)
    if action == "book_enter":
        from modules.dungeon.repeat import supplies
        return supplies.entrance(frame, page, quota=quota,tier=tier)
    if action == "hero_travel":
        from modules.dungeon.repeat import supplies
        from modules.dungeon import hero
        return supplies.teleport(page,stage=hero.NAME)
    if action in ("hero_walk","hero_open"):
        from modules.dungeon import hero
        return hero.hourglass(page,action)
    if action == "teleport":
        from modules.dungeon.repeat import supplies
        return supplies.teleport(page)
    if action == "book_walk" and page.safe().world():
        # 快速移动到材料本后，沙漏正前方有“实战锻炼 / 日常筹备”双行文字。
        name=activity_marks.plain_label(page,("实战锻炼",),(575,156,1130,475),frame=frame)
        # 实测双行应上下相邻且文字列重叠。用两框高度判断行距，禁止拿旁列分类补齐。
        def below(item):
            if not item.bounds or item.text!="日常筹备":
                return False
            l,t,r,b=name.bounds
            x,y,u,v=item.bounds
            return (min(r,u)>max(l,x) and item.y>name.y and t<y and b<v
                    and y-b<=2*max(b-t,v-y))

        categories=[t for t in page.labels if below(t)] if name else []
        if (name and not page.conversation_prompt() and not page.has("领取","确认","取消","挑战中","开启历练")
                and len(categories)==1 and vision.literal_score(categories[0].text,categories[0].confidence)
                and not any(position.inside(t.x,t.y,(1000,475,1540,705))
                            and t.text not in ("实战锻炼","日常筹备") for t in page.labels)):
            return name
    if action == "book_open" and page.safe().world():
        from modules.dungeon import hero
        return hero.gate(page,"实战锻炼","日常筹备",(570,110,1140,445))
    if action == "reward_menu" and page.safe().world() and not page.has("确认", "取消", "花费"):
        # 只识别战后奖励入口，不在此处确认费用。
        return page.only(("领取奖励",), (1050, 520, 1235, 610))
    if action == "dismiss" and page.safe().obtained():
        return page.only(("点击空白区域关闭",), (700, 930, 1220, 1040))
    if action=="agenda":
        return menu_title(page.safe(),control=True)
    if action == "hero_card":
        from modules.dungeon import hero
        return hero.card(frame,page)
    if action in ("hero_list","gear_list","supplies"):
        # 新增行装后左栏可滚动，标题及说明必须出现在同一行。整列平移不改变分类的实际含义。
        from modules.management.energy import energy
        if (not page.safe().only(("待办事项",), (65,20,245,65))
                or page.has("确认","取消","领取","进入历练","点击空白区域关闭","放弃","弹窗","重新挑战")
                or energy.agenda_title(page)!="历练"):
            return None
        # 分类列表随账号进度上下移位。四字标题在左栏唯一即可定位，副标题和其他栏目不参与。
        title={"supplies":"日常筹备","gear_list":"行装整顿","hero_list":"手法积累"}[action]
        return material_cards.section_title(page,title,(269,283,458,817))
    if action in ("roam","training") and page.safe().only(("待办事项",),(65,20,245,65)):
        from modules.management.energy import energy
        # 不能以左上当前页名作为常驻页签。只读调用可提供页面证据，真实操作必须重测按钮。
        if action=="training":
            return energy.training_tab(frame,page)
        title=energy.agenda_title(page)
        if not title or title=="城中漫游" or frame is None:
            return None
        return roam_tab(page,frame)
    if action in ("bindings_scroll","bindings_back"):
        return keyboard_header(page,frame)
    if action in ("bindings","battle"):
        return graphics_tab(page,frame,action)
    if action in ("back", "mode", "lower", "upper"):
        from modules.combat import combat
        if action=="back" and (menu:=menu_title(page.safe())):
            return menu
        return combat.mode_row(page)
    if action in ("menu","todo") and page.safe().dialog():
        raise RuntimeError("探索界面上还有未核实的弹窗，未打开菜单")
    if action in ("menu", "todo") and page.safe().world():
        # 键盘导航使用右上角稳定的 Alt 标记作为复查位置，绝不点击这个图标。
        # 实机深色背景会漏掉 Alt。统一使用稳定的下方探索快捷键核对前后帧。
        wheel=page.exact(("功能轮盘","功能轮盘Tab"),(1650,1010,1880,1060))
        if wheel:
            return wheel
        # 快捷键仅供打开菜单的键盘步骤定位。探索快读已有固定框时也只作页面证据。
        alt=[t for t in page.labels if t.text=="Alt" and position.inside(t.x,t.y,(1750,55,1900,150))]
        if len(alt)==1 and alt[0].sample and vision.PAGE_SCORE<alt[0].confidence<=1:
            return alt[0]
        return activity_marks.plain_label(page,("Alt",),(1750,55,1900,150),frame=frame)
    if action=="enter":
        # 断线重进必须看清完整开始行，并排除标题动画后方的任何新交互。
        if title_blocked(page) or not login_menu(page,frame=frame):
            return None
        return start_label(page,frame,strict=True)
    return None


def _title_text(label,frame=None):
    """中央标题允许白名单内一字误读。低分片段仅用于引导原字框补读。"""
    names=("白银之城",)
    if frame is not None and label.bounds and label.confidence<=vision.PAGE_SCORE:
        label=vision.ocr_review.measured(frame,label,names,minimum=activity_marks.READ_MIN)
    return bool(vision.page_word(label.text,label.confidence,names))


def title_blocked(page):
    """从本帧局部或完整文字页查找阻断提示。返回真时禁止唤醒，更新与身份验证按原规则直接交还。"""
    page.check_update()
    return page.blocking_notice() or page.has(
        "验证码","验证身份","扫码","登录","密码","同意","协议","确认","取消","更新","充值","支付",
        "购买","重试","断开","连接失败","选择服务器","维护","修复游戏","是否退出","领取","实名","公告详情")


LOGIN_ROWS={"公告":276,"设置":377,"登出":477,"修复":577,"退出":998}


def title_hint(page):
    """只给前置观察分流。单个退出按钮不代表开始页，任何线索都不能代替实按前的已登录核验。"""
    if start_visible(page):
        return True
    for item in page.labels:
        if (item.text in LOGIN_ROWS and item.text!="退出" and item.confidence>=.55
                and position.near(item.x,item.y,1858,LOGIN_ROWS[item.text])):
            return True
        if position.inside(item.x,item.y,(908,473,1012,522)) and _title_text(item):
            return True
        if position.inside(item.x,item.y,(852,551,1068,568)) and _english(item.text)=="SILVERPALACE":
            return True
    return False


def login_menu(page,*,wake=False,frame=None):
    """右栏须有唯一的设置、登出及另一项，保持实测行序。首击不以底部退出作为第三项。"""
    found={}
    for label in page.labels:
        y=LOGIN_ROWS.get(label.text)
        if (y is None or label.confidence<.55 or wake and label.text=="退出"
                or not position.near(label.x,label.y,1858,y)):
            continue
        if label.text in found:
            return None
        found[label.text]=label
    if frame is not None and found and (not {"设置","登出"}<=found.keys() or len(found)<3):
        # 右栏先整页后局部，补齐时保留所有同名竞争项。遇到风险字样不能靠局部菜单覆盖。
        core=(1780,245,1919,610 if wake else 1040)
        local=vision.Page(vision.measured_labels(frame,core))
        if title_blocked(local):
            return None
        for item in local.labels:
            y=LOGIN_ROWS.get(item.text)
            if y is None or wake and item.text=="退出" or not position.near(item.x,item.y,1858,y):
                continue
            old=found.get(item.text)
            if old and not item.same_detection(old):
                return None
            if not old or old.confidence<item.confidence:
                found[item.text]=item
    if not {"设置","登出"}<=found.keys() or len(found)<3:
        return None
    rows=[found[k] for k in LOGIN_ROWS if k in found]
    if any(a.y>=b.y for a,b in zip(rows,rows[1:])):
        return None
    # 以必需的设置、登出两行核实同列，第三项须属于这列。更远的可选退出行不提供点击凭据。
    edges=[found[k].bounds for k in ("设置","登出")]
    if frame is not None and not all(edges):
        return None
    def same_column(item):
        if not item.bounds or not all(edges):
            return frame is None
        return max(a[0] for a in (*edges,item.bounds))<min(a[2] for a in (*edges,item.bounds))

    others=[v for k,v in found.items() if k not in ("设置","登出") and same_column(v)]
    if not others:
        return None
    # 前置预检只判断是否应继续等。实按前针对右栏已检测到的弱原文补证，
    # 不通过删掉低分项绕过前面的重名、行序、同列检查，也不把相似词改成登录依据。
    if frame is not None:
        def verified(item):
            if item.confidence<=vision.PAGE_SCORE:
                item=vision.ocr_review.measured(frame,item,(item.text,),minimum=activity_marks.READ_MIN)
            return item if vision.PAGE_SCORE<item.confidence<=1 else None

        setting=verified(found["设置"])
        if not setting or not verified(found["登出"]):
            return None
        if not any(vision.PAGE_SCORE<v.confidence<=1 for v in others) and not any(map(verified,others)):
            return None
        return setting
    return found["设置"]


def _signed_menu(page,frame):
    """只返回这一帧已核实的设置行。右栏、遮挡及清晰度共同证明本人已登录。"""
    if getattr(frame,"shape",None)==(1080,1920,3) and not title_blocked(page) and vision.clear_frame(frame):
        return login_menu(page,wake=True,frame=frame)
    return None


def signed_title(page,frame):
    return bool(_signed_menu(page,frame))


def _wake_menu(ctx,page,frame):
    """只在预检首击的同一焦点代次使用右栏。断线恢复仍按原来的明确按钮核实。"""
    if (ctx.task_id=="preflight" and ctx.phase=="enter" and vars(ctx).get("_loading")
            and vars(ctx).get("_title_wake")==ctx.focus_epoch==ctx.frame_epoch
            and not ctx.focus_pending.is_set()):
        return _signed_menu(page,frame)
    return None


def title_wake_allowed(ctx,page,frame):
    return bool(_wake_menu(ctx,page,frame))


def _english(text):
    return "".join(unicodedata.normalize("NFKC",text).upper().split())


def start_visible(page):
    """仅否决空白唤醒。整行、分词或重复英文已经出现，仍须另证同一行、边界和实际落点。"""
    parts=sorted((t.x,_english(t.text)) for t in page.labels
                 if position.inside(t.x,t.y,(695,738,1220,788)))
    return (any("CLICKTOSTART" in _english(t.text) for t in page.labels)
            or "CLICKTOSTART" in "".join(word for _,word in parts if word and word in "CLICKTOSTART"))


def start_label(page,frame=None,*,strict=False,local_reads=None,local_only=False):
    """识别完整英文或同一行分词，返回这行实际包围框。仅标题动画的已知字样可同屏。"""
    words=[]
    title=[]
    for t in page.labels:
        if not position.inside(t.x,t.y,(360,180,1560,920)) or t.text in LOGIN_ROWS and position.near(
                t.x,t.y,1858,LOGIN_ROWS[t.text]):
            continue
        if position.inside(t.x,t.y,(908,473,1012,522)) and _title_text(t,frame):
            title.append(t)
            continue
        piece=_english(t.text)
        if (t.bounds and position.inside(t.x,t.y,(695,738,1220,788)) and piece
                and piece.isascii() and piece.isalpha() and piece in "CLICKTOSTART"):
            words.append(t)
            continue
        if (position.inside(t.x,t.y,(852,551,1068,568)) and len(piece)<=13
                and piece.isascii() and piece.isalpha() and piece in "SILVERPALACE"):
            continue
        if strict:
            return None
    words.sort(key=lambda item:item.x)
    if len(title)>1:
        return None
    joined="".join(_english(t.text) for t in words)
    if frame is not None and not local_only and joined!="CLICKTOSTART":
        # 整页英文会因渐变缺字。只对本帧局部做一次完整行定位，触边或多行不能参与唤醒。
        if start_visible(page):
            return None
        local=vision.sections(frame,(vision.text_area((690,712,1230,815)),))
        if local_reads is not None:
            local_reads.append(local)
        if title_blocked(local):
            return None
        line=start_label(local,frame,strict=strict,local_only=True)
        if line:
            l,t,r,b=vision.text_area((690,712,1230,815))
            x,y,u,v=line.bounds
            if not (l<x<u<r and t<y<v<b) or any(
                    not (x<=item.x<u and y<=item.y<v) for item in words):
                return None
        if line and title and title[0].y>=line.bounds[1]:
            return None
        return line
    if not words:
        return None
    # 同行文字的纵向投影须相交，禁止把不同行的 CLICK 和 START 拼成一个控件。
    if max(t.bounds[1] for t in words)>=min(t.bounds[3] for t in words):
        return None
    if joined!="CLICKTOSTART":
        return None
    l=min(t.bounds[0] for t in words)
    r=max(t.bounds[2] for t in words)
    top=min(t.bounds[1] for t in words)
    bottom=max(t.bounds[3] for t in words)
    x,y=(l+r)//2,(top+bottom)//2
    if (not position.near(x,y,960,763) or title and title[0].y>=top
            or not 0<l<r<1920 or not 0<top<bottom<1080):
        return None
    score=min(t.confidence for t in words)
    if score<=vision.PAGE_SCORE and frame is not None:
        # 只有 v3 已读出整行英文，且同行实测框、标题和位置都成立，才补同一小行。
        word,score=vision.ocr_review.reconsider(frame,(l,top,r,bottom),(joined,score),
                    pattern=r"(?i)CLICKTOSTART",minimum=activity_marks.READ_MIN)
        if _english(word)!="CLICKTOSTART":
            return None
    if not vision.PAGE_SCORE<score<=1:
        return None
    return vision.Label("已登录开始",x,y,score,bounds=(l,top,r,bottom))


def wake_label(page,frame):
    """本人已登录且首击获准时，优先用英文。闪烁期沿用右栏唤醒，位置随实测菜单平移。"""
    return _wake_from_menu(page,frame,login_menu(page,wake=True,frame=frame))


def _wake_from_menu(page,frame,menu):
    """只用本次判定刚实测的同帧右栏。临按使用其自己的新图重新定位。"""
    if not menu:
        return None
    local=[]
    current=start_label(page,frame,local_reads=local)
    if current:
        return current
    # 局部发现的完整英文或新提示也是否决证据，不能在返回空值时丢掉。
    if start_visible(page) or any(title_blocked(p) or start_visible(p) for p in local):
        return None
    # 可读残片不能当无字动画。无字时只允许已授权的首击唤醒，不从右栏外推可点击按钮。
    if any(t.bounds and position.inside(t.x,t.y,(695,738,1220,788))
           and (piece:=_english(t.text)) and piece.isascii() and piece.isalpha() and piece in "CLICKTOSTART"
           for p in (page,*local) for t in p.labels):
        return None
    # 此处只有登录后无字唤醒这一项许可。菜单锚点限定本组唤醒位置，不给英文按钮或续击定位。
    x,y=960+menu.x-1858,763+menu.y-377
    sample=(x-72,y-18,x+73,y+19)
    if any(t.bounds and t.bounds[0]<=x<t.bounds[2] and t.bounds[1]<=y<t.bounds[3]
           and not (_english(t.text).isalpha() and _english(t.text) in "CLICKTOSTART")
           for p in (page,*local) for t in p.labels):
        return None
    return vision.Label("已登录菜单",x,y,menu.confidence,sample=sample)


def start_words(frame):
    """保留只读接口，字样不完整时不能作为进城凭据。"""
    page=vision.sections(frame,(vision.text_area((690,712,1230,815)),))
    return "CLICKTOSTART" if start_label(page,frame) else ""


def _start_ready(ctx):
    """进城控制器负责整轮重试。这里只在已核准的标题上核对本组画面，不持临按凭据等秒。"""
    prior=vision.recent(ctx)
    managed="_title_cursor" in vars(ctx) or "_reentry_epoch" in vars(ctx)
    # 外层已从当前帧的右栏补全菜单。不要再用未补字的整页拒掉它，下一步仍核实实测按钮。
    initial=prior[0] if prior and (managed or login_menu(prior[1])) else None
    # 受托组的两张相邻帧只判断字样是否仍在；单步入口没有外层补读，使用公共五轮。
    frame=None
    for frame in retrying.samples(ctx,initial=initial,observe_only=True,deadline=ctx.end,
                                  attempts=2 if managed else retrying.MAX_RETRIES+1,
                                  pause=.12 if managed else None,notify_after=2 if managed else 1):
        if frame is None:
            continue
        page=prior[1] if frame is initial else vision.recognized(frame)
        page.check_update()
        if page.has("验证码","扫码","登录","同意","更新","购买","充值","确认","取消","重试","断开","支付","协议"):
            clicks.failed(ctx,"blocked",frame=frame)
            raise RuntimeError("未识别到预期的已登录开始页")
        if vars(ctx).get("_title_wake") is not None:
            menu=_wake_menu(ctx,page,frame)
            if menu and (current:=_wake_from_menu(page,frame,menu)):
                return frame,current
        elif (current:=target(page,"enter",frame)):
            return frame,current
        elif "_title_cursor" in vars(ctx) and signed_title(page,frame):
            from modules.control import screen_guard
            raise screen_guard.TitleChanged("已登录标题的开始字样正在渐变，尚未按下")
    if managed:
        from modules.control import screen_guard
        change=screen_guard.TitleChanged("开始页字样尚未稳定，未按下")
        # 首击尚未登记。把这一次缺字交给外层，不能借上次撤回的鼠标动作证明本次已报告。
        startup=vars(ctx).get("_title_wake") is not None and "_reentry_epoch" not in vars(ctx)
        if startup and frame is not None and frame is ctx._frame:
            change._entry_read_at=vars(ctx).get("_trace_frames")
        clicks.failed(ctx,"read",frame=frame,error=change if startup else None)
        raise change
    clicks.failed(ctx,"timeout")
    raise RuntimeError("未读清已登录首页的开始文字，未点击")


def _navigation_ready(ctx,action):
    """目标菜单已经出现就直接用，识别不到时先等，再看下一帧。"""
    prior=vision.recent(ctx) if action!="mail_back" else None
    for frame in retrying.samples(ctx,initial=prior[0] if prior else None,observe_only=True,deadline=ctx.end):
        if frame is None:
            continue
        if action=="mail_back":
            # 长信可能让上次回读过期。用新帧核实收件箱，按下前再看一帧。
            from modules.daily_rewards import chores
            from modules.management.orchestration import feedback
            try:
                page=chores._safe(chores.mail_page(frame,expected=True,ctx=ctx))
            except vision.TimedOverlay as exc:
                clicks.failed(ctx,"read",frame=frame,error=exc)
                feedback.detail(ctx,getattr(exc,"code","mail_cover"))
                continue
            except vision.ResourcePrompt:
                clicks.failed(ctx,"blocked",frame=frame)
                feedback.detail(ctx,"mail_blocked")
                raise
        else:
            page=vision.recognized(frame)
        try:
            page=vision.clear_navigation(page)
            current=target(page,action,frame,ctx=ctx)
        except vision.TimedOverlay as error:
            clicks.failed(ctx,"read",frame=frame,error=error)
            continue
        ctx.check()
        if frame is not ctx._frame or ctx.focus_epoch!=ctx.frame_epoch or ctx.focus_pending.is_set():
            clicks.failed(ctx,"motion",frame=frame)
            continue
        if current:
            if action=="mail_back" and not frame.flags.writeable:
                ctx._mail_read=(frame,page)
            return frame,current
    clicks.failed(ctx,"timeout")
    if action=="mail_back":
        from modules.recovery import menu_recovery
        raise menu_recovery.Unreadable("多次重读仍未核实收件箱，未按返回")
    raise RuntimeError("未识别到预期的操作入口，重新读取后仍未确认")


def step(ctx, action, *, quota=None):
    """使用同一份可选预算核对两帧目标，并在动作前检查画面变化。只执行一次。"""
    ctx.phase = action
    if action in passbook.ACTIONS:
        before=passbook.wait(ctx,action)
        if action not in ("pass_experience","pass_items"):
            return passbook.send(ctx,before,action)
        # 单步只办理指定页签的这一次领取。原票据交回行令专用回读，失败保留待核记录。
        from modules.daily_rewards.click_result import checking
        from modules.management.resources import receipts
        with checking(ctx):
            ticket=passbook.send(ctx,before,action)
            ctx._pass_receipt=(before,ticket,ctx.focus_epoch)
            try:
                current=passbook.wait(ctx,previous=before,expect=before.tab)
            finally:
                ctx._pass_receipt=None
            clicks.confirm(ctx,frame=current.frame)
        receipts.finish(ctx,ticket)
        return ticket
    if action in affairs.WALK_SECONDS or action in ("coffee_open","vine_open","coffee_travel","vine_travel"):
        # 单步与完整活动共用地标、地图和未发重定位，不能直接点击传送文字。
        return affairs.send(ctx,*affairs.wait(ctx,(action,)))
    if action == "enter":
        frame, second = _start_ready(ctx)
    elif action in vision.NAVIGATION and quota is None:
        frame,second=_navigation_ready(ctx,action)
        if action in activity_marks.FIXED:
            # 手动单步同样要核实棋盘标题条和首卡杯身，不能点击文字中心替代业务控件。
            return affairs.send(ctx,action,second,(vision.recognized(frame),frame))
    else:
        # 每次只核对本次动作、档位与额度。任一帧丢字就重建前后帧，不能把不同场景拼成一组。
        first=None
        report_key=None
        epoch=ctx.focus_epoch
        for frame in retrying.pairs(ctx,pause=.13,deadline=ctx.end):
            if frame is None or epoch!=ctx.focus_epoch or ctx.frame_epoch!=epoch:
                first=None
                epoch=ctx.focus_epoch
                continue
            page=vision.recognized(frame)
            page.check_update()
            try:
                second=target(page,action,frame,quota=quota,ctx=ctx)
                if action=="vine_report" and second:
                    key=affairs.report_identity(page)
                    if not key or report_key is not None and key!=report_key:
                        clicks.failed(ctx,"unstable",frame=frame,expected="结算")
                        first=None
                        continue
            except vision.TimedOverlay:
                clicks.failed(ctx,"read",frame=frame)
                first=None
                continue
            ctx.check()
            if action=="vine_report" and second:
                if frame is not ctx._frame or ctx.focus_epoch!=epoch or ctx.focus_pending.is_set():
                    clicks.failed(ctx,"motion",frame=frame,expected="结算")
                    first=None
                    continue
                # 新的一轮也不能把明确的另一局胜负当成原结果。只延续这组字，实际按钮重定位。
                report_key=key
            # 每帧都由同一动作、原关名与预算独立选出唯一控件，位置以当前帧为准。
            if (first and second and first.text==second.text and ctx.focus_epoch==epoch and not ctx.focus_pending.is_set()
                    and frame is ctx._frame):
                if action=="vine_report":
                    report_page=page
                break
            if first is not None:
                clicks.failed(ctx,"unstable",frame=frame)
            elif not second:
                clicks.failed(ctx,"read",frame=frame)
            first=second
        else:
            clicks.failed(ctx,"timeout")
            raise RuntimeError("多次双帧核对仍未确认同一操作入口，未发送动作")
    if action=="enter":
        # 只在本次授权和原帧有效期内传递实测点。临按看护独立核查右栏或完整英文。
        ctx.check()
        if frame is not ctx._frame or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch:
            clicks.failed(ctx,"motion",frame=frame)
            raise retrying.FrameChanged("开始页原帧已失效，未点击")
        point=(second.x,second.y)
        ctx._entry_target=(frame,point,ctx.game,ctx.focus_epoch,ctx.delivered)
        ctx._entry_measured=second.bounds is not None
        try:
            ctx.click(*point)
        finally:
            ctx._entry_target=None
            vars(ctx).pop("_entry_measured",None)
        return point
    verified=frame
    if action not in vision.NAVIGATION or action in ("disconnect","teleport","hero_travel"):
        # 按当前同名控件重新定位，扫光或动画不与上一帧做逐像素差。断线仍须四行原文和深色确认字。
        def current_target(fresh):
            nonlocal second
            page=vision.recognized(fresh)
            current=target(page,action,fresh,quota=quota,ctx=ctx)
            if not current or current.text!=second.text:
                return False
            if action=="vine_report" and not affairs.same_report(report_page,page):
                clicks.failed(ctx,"unstable",frame=fresh,expected="结算")
                return False
            if action=="disconnect":
                l,t,r,b=current.bounds
                ink=(fresh[t:b,l:r].mean(2)<110).mean()
                if not .03<ink<.55:
                    return False
            second=current
            return True
        verified=retrying.require_view(ctx,current_target,"本页同一操作入口")
    if action in ("vine_skip","vine_leave_offer","vine_lesson_seal","vine_lesson_lager","vine_lesson_crown","vine_lesson_moon"):
        # 首局教学仅处理当局产生的线索，必须在落点检查的新帧中再次核对完整教学与数字。
        final=target(vision.recognized(verified),action,verified)
        if not final or final.text!=second.text:
            clicks.failed(ctx,"motion",frame=verified)
            raise RuntimeError("教学线索、可选行程或提示已改变，未操作")
        ctx.check()
        ctx.click(final.x,final.y)
        return
    if action in ("book_walk","hero_walk"):
        ctx.key("forward", .72)
        return
    if action in ("book_open", "hero_open", "reward_menu"):
        ctx.key("interact", .085)
        return
    if action in ("lower", "upper"):
        # PC 实测每刻度仅约 20 像素，移动六格可看清第五项，落点远离下拉按钮。
        ctx.scroll_at(520,second.y,-6 if action=="lower" else 6)
        return
    if action=="bindings_scroll":
        # 本次只滚一段，不触碰键帽。下一步必须重新确认标题并读取列表。
        ctx.scroll_at(*KEYBOARD_SCROLL,-30)
        return
    if action=="bindings_back":
        # 退出只读核对页，仅按一次 Esc，绝不使用“重置为默认”旁的操作按钮。
        ctx.key("esc",.075)
        return
    if action=="coffee_info_read":
        # 光标落在已核对的说明正文中间，仅滚动这一个窗口，不点击行程或加号。
        ctx.scroll_at(953,561,-5)
        return
    if action in ("coffee_info_back","coffee_back","vine_room_back","vine_lobby_back"):
        ctx.key("esc",.065)
        return
    if action=="mail_back":
        try:
            ctx.key("esc",.075)
        finally:
            ctx._mail_read=None
        return
    if action in ("menu", "todo", "back", "book_close", "agenda_back", "daily_back","hub_back","affairs_back","affairs_map_back"):
        ctx.key("f2" if action == "todo" else "esc", .075)
        return
    # 历练页签与普通按钮统一使用当前核准的实测中心。
    # 选关、领取及进城请求的结果由拥有下一页判据的调用者核对。发送成功不能代替切页。
    ctx.click(second.x, second.y)
