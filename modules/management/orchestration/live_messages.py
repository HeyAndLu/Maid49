"""供窗外状态条使用的短消息。只重组登记过的角色、关卡和固定事件。"""
import re
from collections import deque

# 退出等待与窗外短消息共用固定文案，避免修改用户提示后丢失对应的状态。
EXIT_IDLE="游戏仍在后台，等桌面空闲后重新核实窗口。F9 可取消。"
EXIT_RECHECK="游戏仍未退出，10 秒后核实进程并处理残留。F9 可取消。"

# 仅匹配任务自身已确认的反馈。未读到角色就没有换人信息，不把按键意图展示成成功。
SWAP=re.compile(r"([1-4]) 号 ([\u4e00-\u9fff]{1,8})\s*·\s*(辅助|破盾|主C|护盾|治疗|奶妈|盾奶)到场")
STEP=re.compile(r"寻找奖励\s*·\s*第 (\d{1,2}) 步 (向左|向右|向前|向后|后退|左移|右移)")
# 左侧是程序内明确的状态标志，右侧是可公开显示的固定短语，不直接复制日志正文。
EVENTS=(
    ("已复核原窗口主菜单","已回到主菜单"),
    # 兼容旧交接消息。交接只说明原窗账号一致，并不代表在菜单重新识别了编号。
    ("主菜单同号核实完成","主菜单交接完成 · 账号一致"),
    ("左下角未读清，转待办核号","左下角未读清，转待办核对"),
    ("已保留当前游戏现场","已保留现场，未回菜单"),
    ("检测到月卡","核对当日月卡"),
    ("月卡回执 · 已核实当天奖励","已收到月卡回执"),
    ("月卡领取完成 · 正在返回主菜单","月卡已领，返回主菜单"),
    ("月卡领取完成","月卡已领，核对账号"),
    ("月卡领后账号核对通过","月卡核对完成"),
    ("已核实右侧登录菜单","已核实登录菜单"),
    ("重案回顾 ·","已选周本，核对次数"),
    ("本周重案已领完","周本已领完，继续日常"),
    ("本周重案安排已完成","周本已完成，继续日常"),
    ("周本优先，体力到","先攒周本体力，继续日常"),
    ("开局只读 · 活跃","已核实活跃和足迹"),
    ("本周可收取","已核对本周剩余次数"),
    ("周本 · 沿红毯","沿红毯寻找光圈"),
    ("周本 · 原地搜索光环","转身寻找奖励光圈"),
    ("周本 · 光环未变近","正在调整方向"),
    ("周本 · 靠近","正在靠近奖励光圈"),
    ("周本 · 光环","正在对准奖励光圈"),
    ("周本领奖提示正在变化","确认领取提示"),
    ("开场尚未出手","核对战斗目标"),
    ("奖励寻路 · 先转镜","转向奖励光圈"),
    ("暂未看清奖励标记","停步，重新确认奖励"),
    ("奖励原地复核 ·","原地复核本场奖励"),
    ("停步后出现领取提示","找到本场领取提示"),
    ("停稳后又看到原宝箱","已找回原宝箱，重新对准"),
    ("奖励标记已消失","重新核对原关奖励"),
    ("已从历练列表返回，未进入战斗","已核对关卡，返回城市"),
    ("周本备战确认","周本队伍就绪，等待开战"),
    ("周本原地寻找奖励","转动视角寻找奖励"),
    ("周本光环 ","正在靠近周本奖励"),
    ("周本已打开领奖面板","核对周本单份费用"),
    ("已按下周本单份领取","已点领取，等待周本回执"),
    ("周本成功领取一次","周本到账，消耗 60 点"),
    ("周本本次已核账 · 次数减少一次","周本已核账，消耗 60 点"),
    ("已确认周本掉落","周本掉落已确认"),
    ("已点击进入历练一次","已点进入，等待开战"),
    ("已核对首领与倒计时","首领与倒计时已确认"),
    ("纪事本周经验已满","行令经验已满，跳过纪事"),
    ("原奖励仍在","找到原奖励，继续靠近"),
    ("奖励已找回","已回到奖励点"),
    ("已到奖励点","到达奖励点"),
    ("有原奖励先接回","返回原副本查找奖励"),
    ("自动绕行第","绕开障碍，重新定位"),
    ("正在找回奖励标记","重新寻找奖励标记"),
    ("受阻后重新定位","受阻，调整路线"),
    # 旧事件兼容现有的简短提示。
    ("随机水平转镜","重新寻找奖励标记"),
    ("传送纠错","地图仍在，重试快速移动"),
    ("首个战斗动作","战斗已开始"),
    ("主输出补切","仍在原位，补切主输出"),
    ("本次运行已核实红藤 2 倍速","本轮已确认 2 倍速"),
    ("原店回执未读清","下一手核对换货费"),
    ("已核实换货","商店已刷新"),
    ("普通局构筑","已启用普通局构筑"),
    ("本店尚有货位未读清","保留线索，继续下回合"),
    ("跳过本店选购","货架未读清，本店跳过"),
    ("只跳过这一店","从下轮继续构筑"),
    ("按新店实际余额","新店继续构筑"),
    ("原货架完整","继续本店选购"),
    ("补充完成，已用","已用库存稳定剂补充精力"),
    ("已点再来一次","原地再战"),
    ("已核实活动名称与交互位置","到达活动入口"),
    ("长战斗 ·","战斗仍在继续"),
    ("未确认到场，跳过该段","换人未成功，普攻过渡"),
    ("暂时不清，跳过该段","轮盘暂不可见，普攻过渡"),
    ("向右翻页","行装列表  ·  向右翻页"),
    ("向左翻页","行装列表  ·  向左翻页"),
    ("处决窗口补切","处决窗口  ·  补切主输出"),
    ("本段普攻","技能未就绪，普攻过渡"),
    ("教学已关闭","已关闭教学"),
    ("教学纠错","推进教学提示"),
    ("已处理战斗暂停","继续战斗"),
    ("已切回游戏","已回到游戏"),
    ("已确认简化模式","简化模式已确认"),
    ("自动切人和自动大招均已关闭","已确认手动切人和绝技"),
    ("已在历练，跳过切页","已在历练页"),
    ("继续挑战同一","继续挑战当前副本"),
    ("已回到探索","回到探索界面"),
    ("已领完活跃","活跃奖励已领完"),
)


def describe(text):
    """将本次运行的一行提示转成公开短语，未知内容返回空串。"""
    if not isinstance(text,str) or len(text)>420 or "\n" in text:
        return ""
    # 只允许杯数、关号、已结清点数等白名单字段出现在录屏。余额和识别到的顾客名称不展示。
    # 只展示程序自身的固定提示和限制范围内的进度，不复制启动器、游戏或系统的原始内容。
    if re.fullmatch(r"左下角核号 · v6 两帧一致 · [0-9]+ 毫秒",text):
        return "左下角编号两帧一致"
    if progress:=re.fullmatch(r"正在检查资源完整性 ((?:[0-9]{1,2}[.][0-9]{2}|100[.]00))%",text):
        return f"资源检查  ·  {progress[1]}%"
    # 两段加载各有自己的百分数，只展示由程序生成的固定提示。
    if shader:=re.fullmatch(r"正在编译着色器(?: ((?:[0-9]{1,2}[.][0-9]{2}|100[.]00))%)?，完成后自动进城",text):
        return "正在编译着色器"+(f"  ·  {shader[1]}%" if shader[1] else "")
    if text in ("地产协助 · 先领报告，返回后查看空位","地产协助 · 报告已领取，继续补位",
                "地产协助 · 仍有空位，等候岗位显示"):
        return text
    if capacity:=re.fullmatch(r"地产协助 · (?:新倒计时已出现，)?已用 ([0-9]{1,2})/([0-9]{1,2})(?:，查看空闲岗位)?",text):
        return f"地产协助  ·  已用 {capacity[1]}/{capacity[2]}"
    if filled:=re.fullmatch(r"地产协助 · 新派 ([0-9]{1,2}) 组，协助位 ([0-9]{1,2})/([0-9]{1,2})(?: · (?:容量未满，复查后未见可用空岗|当前空闲角色不足两人))?",text):
        return f"地产新派 {filled[1]} 组  ·  已用 {filled[2]}/{filled[3]}"
    # 战斗进度只允许已发动作数，格式固定，不转发原始识别文本。
    if text in ("红藤大厅已退出，正在加载白银城","旅馆已退出结算页，正在加载白银城"):
        return text
    if entering:=re.fullmatch(r"进城点击 · ([1-5])/5",text):
        return f"正在进城  ·  {entering[1]}/5"
    if sent:=re.fullmatch(r"进城已发送 ([1-5])/5 次，等待城市画面",text):
        return f"等待城市画面  ·  已发送 {sent[1]}/5"
    if retry:=re.fullmatch(r"行令重读 · 第 ([1-5])/5 次",text):
        return f"核实行令页面  ·  第 {retry[1]}/5 次重试"
    if retry:=re.fullmatch(r"重试等待 · 第 ([2-5]) 次，等 ([1-4]) 秒后重读",text):
        return f"第 {retry[1]} 次重试  ·  {retry[2]} 秒后重读"
    if home:=re.fullmatch(r"主菜单纠错 · 第 ([12])/2 次，逐层核实返回，不重复领取",text):
        return f"返回主菜单纠错  ·  {home[1]}/2"
    if sight:=re.fullmatch(r"奖励原地复核 · 第 ([1-5])/5 次，未移动或按 F",text):
        return f"原地核实奖励  ·  {sight[1]}/5"
    if text=="已核实主菜单，重新尝试当前未完成项":
        return "已回到主菜单，继续当前项"
    if fight:=re.fullmatch(r"战斗进行中 · 已出招 ([1-9][0-9]{0,4}) 次",text):
        return f"战斗中  ·  已出招 {fight[1]} 次"
    # 窗外仅展示两个固定地名和观测秒数，原始画面文字与账号信息留在程序内。
    if arrival:=re.fullmatch(r"正在核对(咖啡柜台|红藤牌桌) · 已等 ([1-9][0-9]{0,2}) 秒",text):
        return f"等{arrival[1]}  ·  {arrival[2]} 秒"
    if focus:=re.fullmatch(r"正在切回游戏 · (等待前台|等待已有按键松开|原游戏有弹窗或尚未可用|当前前台有系统交互或遮挡|(?:系统桌面占焦|前台正在切换|桌面尚未就绪|没有活动窗口|资源管理器的其他窗口占焦|有对话框等待处理|分身执行端占焦|其他程序的隐藏窗口占焦|其他程序的最小化窗口占焦|前台程序身份未确认|桌面小组件有待处理窗口|桌面小组件占焦|输入法窗口占焦|系统菜单占焦|其他程序窗口占焦)，(?:游戏区域被挡|暂不能使用原窗口标题栏)|原窗口仍最小化|已申请切回，等待系统确认|正在核对原窗口的空白标题栏|已点标题栏，等待前台回执|标题栏暂不可用或未响应，未点击|游戏窗口有遮挡，等待露出) · 已申请 ([0-9]+) 次(?: · 标题探查 ([0-9]+) 次 · 实点 ([0-2]) 次)?，F9 可停止",text):
        if focus[3] is not None:
            return f"切回游戏 · {focus[1]} · 申请 {focus[2]} 次 · 标题探查 {focus[3]} 次 · 实点 {focus[4]} 次"
        return f"切回游戏 · {focus[1]} · 已申请 {focus[2]} 次"
    if group:=re.fullmatch(r"进城点击组已到时限，已发 ([1-5])/5，等待进城，不补发",text):
        return f"已发 {group[1]}/5 次，等待进城"
    launch={
        "已轻点原启动器上沿，等待核实前台。未点击开始游戏。":"已请求原启动器切回，正在检查焦点",
        "已核实本次游戏进程，等待原窗口稳定，不会重复启动。":"游戏已启动，等待原窗口就绪",
        "正在重新定位分身内原游戏的标题栏，F9 可停止":"正在定位分身内的原游戏标题栏",
        "分身有小窗遮挡，已请求平移原游戏，等待核实新画面":"原游戏正在避开小窗，等待新画面",
        "原游戏窗口已移动，已松键并作废旧坐标，重新读取画面":"已核实原游戏新位置，正在重新读取画面",
        "柜台没有浮字，已核实店员和咖啡机标记，向前一步":"找到咖啡机，正在靠近",
        "室内快捷栏已核实，从当前位置打开主菜单":"正在打开主菜单",
        "正在切回游戏，F9 可停止":"正在切回游戏",
        "游戏暂时失焦，已松键，正在切回原游戏。F9 可停止":"已松键，正在切回原游戏",
        "还在等游戏回到前台，可点游戏标题栏继续。F9 可停止":"等游戏回前台  ·  可点标题栏",
        "原游戏刚退出，等官方启动器就绪。按 F9 可取消。":"等启动器就绪  ·  F9 取消",
        "已复用当前官方启动器，等待开始游戏按钮":"等待启动器就绪",
        "已调用一次官方启动器，等待游戏或开始游戏按钮":"正在打开启动器",
        "已点击一次开始游戏，等待新的前台游戏窗口":"正在启动游戏",
        "正在恢复官方启动器，等待原窗口无遮挡。F9 可停止。":"正在恢复启动器前台",
        "已请任务栏切回唯一的官方启动器，正在核实前台。":"等原启动器到前台",
        "正在恢复本次游戏窗口，未向其他应用输入。":"正在切回新开的游戏",
        "已启动游戏，等待手动切回原窗口。":"等你切回游戏",
        "发现游戏进程，正在等原主窗或正常退出。持续无窗口且无活动两分钟才核对残留。":"等待原游戏显示或退出",
        "已请求结束无窗口的旧游戏，正在核实退出":"正在确认旧游戏退出",
        "仍在等原游戏主窗或退出，未重复启动。F9 可停止。":"等原游戏显示或退出",
        "等待桌面空闲后核实旧游戏，按 F9 可取消。":"等桌面空闲  ·  F9 取消",
        "原游戏窗口已出现，继续核对原窗口":"核对原游戏窗口",
        "已核实游戏窗口，等待已登录开始页或城市场景":"等待开始画面",
        "正在检查资源完整性，等待读取进度":"正在检查游戏资源",
        "加载时游戏窗口移动，已核实原窗口，重新读取画面":"窗口已对齐，继续加载",
        "已发现新游戏，等桌面空闲后核对原窗口。按 F9 可取消。":"游戏已打开，等桌面空闲",
        "已到开始页，等待开始提示":"等待开始提示",
        "已进入加载，等待城市画面":"正在进城",
        "已到开始页，核对右侧登录菜单":"核对右侧登录菜单",
        "已核实游戏主菜单，准备交给本次任务":"已到主菜单，准备执行",
        "本轮已核对，3 秒后正常关闭游戏。按 F9 可取消。":"3 秒后关游戏  ·  F9 取消",
        "游戏窗口已关，正在等后台退出":"正在等游戏退出",
        "游戏仍在后台清理，助手会继续等":"游戏仍在后台清理",
        EXIT_IDLE:"等桌面空闲  ·  F9 取消",
        EXIT_RECHECK:"10 秒后核实进程  ·  F9 取消",
        "已请求结束残留游戏，正在核实退出":"正在核实退出",
        "游戏已关闭，助手保留在桌面":"游戏已退出"}
    if text in launch:
        return launch[text]
    # 与 Controller._resume_focus 的两位小数秒数格式一致，窗外只展示核实原窗口后的固定结论。
    if re.fullmatch(r"已切回原游戏，暂停 [0-9]+[.][0-9]{2} 秒，按当前页面继续",text):
        return "已切回原游戏，按当前页面继续"
    if wait:=re.fullmatch(r"开始提示尚未出现，已等 ([0-9]{1,4}) 秒",text):
        return f"等开始提示  ·  {wait[1]} 秒"
    if step:=re.fullmatch(r"咖啡制作 · 第 ([1-9][0-9]?) 杯 · (咖啡豆|配料|加热|奶泡)",text):
        return f"第 {step[1]} 杯  ·  {step[2]}"
    if text=="已确认第二格为配料，切到配料页重新核实":
        return "第二格为配料  ·  核对配料货架"
    if text.startswith("咖啡制作 · 尚未选料"):
        return "尚未选料  ·  继续核对首单"
    if text.startswith("咖啡制作 · ") and text.endswith("已选材料不会再点"):
        return "重新核对订单和勾选"
    if text.startswith("咖啡制作 · 选豆多次未读清，按 Esc"):
        return "暂停重读订单  ·  保留原局"
    if text.startswith("咖啡制作 · 已按「") and text.endswith("保留本局和已选材料"):
        return "已处理暂停  ·  接续原局"
    if text in ("已确认返回日常营业列表","已确认返回峰值营业列表"):
        return text
    if (text.startswith("营业未达标，实读行程")
            or text=="营业未达标，已确认本局零道具、未发领取，未扣点"):
        return "营业未达标  ·  本局未扣行程"
    # 第五、六、七关实读为 15、15、20 点。只提取已适配的票价，剩余额度不放上屏。
    if order:=re.match(r"咖啡推关 · 第 ([1-7])/7 关 · 本关 ([1-9]|15|20) 点",text):
        return f"日常营业 {order[1]}/7  ·  票价 {order[2]} 点"
    if result:=re.fullmatch(r"咖啡推关 · 第 ([1-7]) 关 ([1-3]) 星 · 本次已用 ([1-9][0-9]?) 点行程",text):
        return f"第 {result[1]} 关 {result[2]} 星  ·  已用 {result[3]} 点"
    if text.startswith("咖啡教学 · 已关闭"):
        return "已关闭咖啡教学"
    if text.startswith("已点击一次开始，票价"):
        return "已提交营业订单"
    if ("开局行程已核账" in text or
            re.fullmatch(r"营业奖励已核账 · 已到账，费用 (?:[1-9]|15|20) 点",text) or
            re.fullmatch(r"咖啡第 [1-7] 关已核账 · 本局 (?:[1-9]|15|20) 点行程",text)):
        return "已核实本次营业行程"
    # 局内短消息只显示系统登记过的牌型与商品名。选择意图和实际到账分开显示。
    if match:=re.fullmatch(r"红藤角色 · 已展开 0([1-6])",text):
        return f"角色选择  ·  0{match[1]}"
    if text.startswith("牌组策略 · "):
        from modules.vine.strategy import gambit_roles
        # 只显示程序内置的角色短语，不把游戏页文本放入录制或悬浮栏。
        for chapter,style in gambit_roles.STYLES.items():
            if text=="牌组策略 · "+gambit_roles.describe(chapter):
                return style.opening
    if text.startswith("牌组 · "):
        from modules.vine.strategy.gambit_rules import DECKS
        for deck in DECKS.values():
            if text.startswith(f"牌组 · {deck.role} · {deck.name} · "):
                return f"{deck.role}  ·  {deck.name}  ·  {deck.plays} 次出牌"
    if status:=re.fullmatch(r"下轮目标 ([0-9]{1,5}) · 起手分按出牌次数折算约 [0-9]+ · (先补分|择优升级)",text):
        return f"下轮 {status[1]} 分  ·  {status[2]}"
    if mark:=re.search(r" · 包厢 ([IV]{1,4}) · 第 ([1-8]/[1-8]) 关$",text):
        return f"包厢 {mark[1]}  ·  第 {mark[2]} 关"
    if text.startswith("红藤推关 · 竞秘成功"):
        return "本关胜利"
    if text in ("红藤结算 · 跳过额外行程奖励","红藤推关 · 跳过额外行程奖励"):
        return "已跳过行程奖励"
    if entrance:=re.fullmatch(r"(继续游戏|开始竞秘|选择难度) (I{1,3}|IV|VI{0,3}|最高已解锁)",text):
        return f"{entrance[1]}  ·  {entrance[2]}"
    if text in ("开始竞秘","选择难度","进入难度页","回合开始","下一回合","关卡说明","胜利奖励"):
        return text
    if turn:=re.match(r"第 (\d{1,2}/\d{1,2}) 回合 · (出牌|弃牌) .+? · (.{2,4})估分",text):
        from modules.vine.strategy.hand_rules import BASE
        if turn[3] in BASE:
            return f"{turn[1]}  ·  {turn[2]}  {turn[3]}"
    # 只从程序固定提示生成短句，保留接续和待核对的区别，不把原始画面内容带入录制日志。
    if partial:=re.fullmatch(r"原有 ([1-4]) 张均符合新计划，仅补选 ([1-4]) 张",text):
        return f"保留 {partial[1]} 张  ·  补选 {partial[2]} 张"
    if text.startswith("本店") and "到下一手核对" in text:
        return "到下一手核对  ·  不重复买"
    # 查看和出售的送达只代表已按下。金额、持有数量都吻合后的专用回读才显示售出。
    if order:=re.fullmatch(r"知情者置换 · 送达编号 [0-9]+ · (查看|出售)第[1-9][0-9]?位.{1,12}",text):
        return "已点查看  ·  核对详情" if order[1]=="查看" else "已点出售  ·  核对持有和余额"
    if reply:=re.fullmatch(r"出售回读 · 实读线索([0-9]{1,3}) · 持有([0-9]{1,2}/[0-9]{1,2})，仅核对原交易",text):
        return f"出售回读  ·  {reply[1]} 则线索  ·  持有 {reply[2]}"
    if text.startswith("出售回读 · ") and text.endswith("，仅核对原交易"):
        defect=text.removeprefix("出售回读 · ").removesuffix("，仅核对原交易")
        if all(word in ("详情仍显示","持有数与容量","余额读数冲突","左上票根与秘密线索余额",
                        "桌边页面仍在切换","接回后目标货位与原店不符","原出售序号或持有名单已变",
                        "公共点击回执尚未绑定原单") for word in defect.split("、")):
            return "出售待核  ·  "+defect
    if swap:=re.fullmatch(r"知情者置换完成 · (.{1,12}) → (.{1,12}) · 持有 ([0-9]{1,2}/[0-9]{1,2}) · 卖买分笔核清",text):
        from modules.vine.strategy.catalog import ITEMS
        if swap[1] in ITEMS and swap[2] in ITEMS:
            return f"置换已完成  ·  {swap[1]} → {swap[2]}  ·  持有 {swap[3]}"
    if sale:=re.fullmatch(r"知情者已出售 · .{1,12} · 秘密线索 ([0-9]+) → ([0-9]+) · "
                          r"持有 ([0-9]+)/([0-9]+) → ([0-9]+)/([0-9]+) · 重新核实第[1-4]格.{1,12}",text):
        if int(sale[2])>int(sale[1]) and int(sale[3])==int(sale[5])+1 and sale[4]==sale[6]:
            return "已核实出售  ·  重新查看货架"
        return ""
    if text.startswith("已核对 特权 · 手牌增加且知情者增加"):
        return "已确认扩容  ·  特权"
    if trade:=re.match(r"已核对 (.{1,12})，本局秘密线索 (\d{1,3}) → (\d{1,3})( · 下一手补核)?$",text):
        from modules.vine.strategy.catalog import ITEMS
        if trade[1] in ITEMS:
            return ("补核到账  ·  " if trade[4] else "已购  ·  ")+trade[1]
    if amount:=re.match(r"桌边服务 · 秘密线索 (\d{1,3}) 则",text):
        return f"桌边服务  ·  {amount[1]} 则线索"
    if receipt:=re.match(r"成功领取 ([12]) 份，本行累计 (\d) 份，消耗 (30|60) 点",text):
        return f"领取 {receipt[1]} 份  ·  使用 {receipt[3]} 精力"
    if match:=SWAP.search(text):
        from modules.combat.profiles import ROSTER
        slot,name,role=match.groups()
        if name in ROSTER:
            action="处决" if "处决提示" in text else role
            return f"{action}  ·  {slot} 号 {name}上场"
    if match:=STEP.search(text):
        count,direction=match.groups()
        return f"寻找奖励  ·  第 {count} 步{direction}"
    # 在名单里匹配已选目标，不能用另一个材料名或动态识别原文拼窗外日志。
    if text.startswith(("手法积累 · ","重案回顾 · ","本次目标 · ")):
        from modules.dungeon import material_cards
        selected=text.split(" · ")[1].strip()
        if selected in material_cards.METHODS+material_cards.CASES:
            return "目标  ·  "+selected
    for keyword,short in EVENTS:
        if keyword in text:
            return short
    if any(piece in text for piece in ("副本轮测","已选","行装整顿","已确认战后奖励","快速移动","进入副本")):
        from modules.management.daily_plan.daily_plan import STAGES
        # 横滑时会同时出现多个副本名，此时不得把第一张可见卡片当成选择结果。
        matches=[name for name in STAGES if name in text]
        if len(matches)==1:
            stage=matches[0]
            if "已确认战后奖励" in text:
                return f"{stage}  ·  战斗胜利"
            if tier:=re.search("已选([一二三四五六]阶)",text):
                return f"{stage}  ·  {tier[1]}"
            if "快速移动" in text:
                return "快速移动  ·  "+stage
            return "前往  ·  "+stage
    return ""


class Feed:
    """只保存当前任务最近三条短消息及相对时间，切换任务后不保留旧内容。"""

    def __init__(self):
        """固定三个可见行，频繁轮切不会造成历史无限增长。"""
        self.recent=deque(maxlen=3)

    def push(self,seconds,short):
        """传入相对秒数和已过滤短消息，返回是否确有新行。"""
        if not short or self.recent and self.recent[-1][1]==short:
            return False
        seconds=max(0,int(seconds))
        self.recent.append((f"{seconds//60:02d}:{seconds%60:02d}",short))
        return True
