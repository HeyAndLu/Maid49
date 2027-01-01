"""本机按次反馈。只接收已过滤的阶段和当前游戏帧中的固定控件，不主动截图或外发。"""
import base64
from collections import deque
import ctypes
from dataclasses import dataclass
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import time
import zipfile
import zlib

from modules.management.resources import state_paths
from modules.management.orchestration import version_info


# 阶段清单与逐条明细分开。每轮保留起点及最近 4096 个步骤，独立明细另有总量与每轮上限。
# 保留旧档，不自动删除。按写入顺序列出最近 300 轮。
_FILE=state_paths.ROOT/"问题反馈.jsonl"
_STEPS=4096
_EACH=1024*1024
_TOTAL=128*1024**2
_RECENT=300
_TIME="%Y-%m-%d %H:%M:%S"
# 仅保存固定中文分类对应的代号，异常文本和脚本输出不进入缓冲区、日志或导出包。
_REASONS={
    "none":"无异常","other":"未能确认本次运行结果","local":"本机文件或系统访问失败",
    "manual":"需要本人处理登录、验证或客户端更新","focus":"游戏窗口、焦点或遮挡状态变化",
    "guard":"输入看护或松键状态待核实","cancel":"用户已停止任务","owner":"账号归属未核实",
    "owner_read":"未能连续读清游戏编号","owner_changed":"本轮账号读数或计划归属不一致",
    "owner_store":"本机账号记录无法核实",
    "receipt":"回执尚未核实，请勿重复操作","cost":"报价、余额或消费限制未通过",
    "limit":"未在本次任务期限内完成","version":"客户端版本或运行权限未核实",
    "exit":"游戏未能正常退出或仍在后台","launch":"游戏启动或开始页未就绪",
    "screen":"当前页面与预期目标不一致","loading":"场景加载或连接未完成",
    "brew_failed":"营业未达标，已核实本局未扣行程",
    "vine_lost":"竞秘单局已确认落败",
}
# 按优先级映射常见中文提示。一次只保留一个固定类别，不保存命中的词或其他异常参数。
_GROUPS=(
    # 先区分读号、换号和本机记录。红藤的角色编号、资源提示都不能仅因含有“编号”归给账号。
    ("owner_read",("多次核对仍未读清账号编号","本页账号编号暂未读清")),
    ("owner_changed",("连续核对时读到不同账号","当前账号与原计划不符","本轮账号已变化","和计划中核对的账号不同")),
    ("owner_store",("本机账号映射","匿名账号映射","缺少原匿名映射","无法核验本机匿名编号","本机账号槽位已满")),
    ("screen",("角色编号","发现资源、账号或确认提示","奖励原地复核","未核实本场战后奖励",
               "宝箱和领取提示均已离开视野","领取处出现其它提示","未看到奖励选项")),
    ("manual",("登录","验证","游戏更新","手动启动","本人")),
    ("guard",("松键","看护","释放","热键","锁屏","休眠","无法注册 F9","F9 已被占用","输入监视","F9 已注销","无法安全确认本次输入状态")),
    ("cancel",("已按 F9 停止","子桌面 F9","取消任务","已停止任务","已按要求停止")),
    ("screen",("主菜单纠错","行令切页","行令页","行令中有额外","行令入口","行令一键收取")),
    ("exit",("前台残留核对不一致","游戏进程仍有活动或窗口","尚未确认旧游戏和引导退出",
             "确认原进程退出","结束原游戏进程","仍在后台","退出状态","退出前核对","游戏退出")),
    ("focus",("失焦","前台","焦点","遮挡","游戏窗口","切窗","最小化")),
    ("owner",("账号","匿名","UID","游戏编号")),
    ("receipt",("待核对","回执","收据","核账","到账")),
    ("cost",("报价","余额","消费","行程不足","保护","额度","精力不足")),
    ("version",("版本","权限","只读","客户端")),
    ("launch",("启动器","游戏停在开始页","游戏启动后","官方入口","重复启动")),
    ("loading",("加载","断线","断开","网络","连接")),
    ("limit",("超时","时限","上限","等待")),
    ("screen",("识别","画面","目标","按钮","页面","未确认","未核实","读清","弹窗")),
)
_FAULTS=frozenset(("failed","locked","release_warning","release_pending"))
# 这些代号只属于单轮反馈的中间步骤。它们不作为控制器阶段、任务或任何输入的许可。
# 等待、准备发送、已发出和实际回执各自有明确的来源，不从按钮文字或按键意图推断成功。
_DETAILS={
    "mail_header_gap":"收件箱标题或容量尚未读全",
    "mail_bulk_gap":"领取全部的文字或状态暂时不清楚",
    "mail_cover":"收件箱有遮挡或画面尚未显示",
    "mail_subject":"已按左栏位置区分兑换邮件标题",
    "mail_blocked":"邮箱画面触发操作或身份提示，未发送输入",
    "mail_ready":"已连续核实邮件批量领取可用",
    "mail_empty":"已连续核实领取全部置灰或没有附件",
    "mail_exit_wait":"已发送邮箱返回，正在核实城市或主菜单",
    "mail_exit_retry":"邮箱返回未确认，重新核实当前页面",
    **{f"mail_retry_{n}":f"第 {n} 次原地重读邮箱，未重复操作" for n in range(1,6)},
    **{f"enter_{n}":f"已发送本组第 {n}/5 次进城点击" for n in range(1,6)},
    "enter_interrupted":"进城组因现场变化提前结束，没有再向原位置补点",
    "menu_first":"原地重读未通过，首次返回主菜单",
    "menu_second":"原地重读仍未通过，第二次返回主菜单",
    "menu_back":"已从确认的当前页发送一次返回",
    "menu_ready":"已连续确认主菜单，重新尝试当前未完成项",
    "menu_limit":"两次主菜单纠错仍未完成本项",
    "pass_recheck":"行令页签未按下，重新核实本页和目标",
    "pass_cover":"行令临按时出现中央轮廓，本帧作废",
    "pass_drift":"行令标题、经验、页签或红点未能同时核实",
    "pass_notice":"行令出现其他操作或资源提示，未继续点击",
    "pass_switch":"已发送本次行令切页，只核对结果",
    "pass_ready":"行令已核实目标页签",
    "pass_head":"行令标题或页签金圈尚未稳定",
    "pass_rows":"纪事栏目尚未读全，正在补读左栏",
    "pass_slide":"纪事任务行正在滑入，丢弃过渡画面，重新核实原页",
    **{f"pass_retry_{n}":f"侦探行令第 {n}/5 次重新取图，不重复操作" for n in range(1,6)},
    "pass_text":"纪事任务用量描述不完整，重新核实原任务行",
    "pass_points":"行令本周经验读数不完整或冲突",
    "pass_collect":"行令一键收取、红点或免费标志尚未同时核实",
    "pass_sent":"本次行令领取已发出，只等待回执",
    "pass_receipt":"行令回执尚未稳定，不重复收取",
    # 只保存阶段，不采集订单、金额、账号或画面。
    "nav_block":"活动导航 · 有战斗或待处理操作",
    "nav_talk":"活动导航 · 交谈提示未排除",
    "nav_anchor":"活动导航 · 等待菜单快捷键",
    "nav_changed":"活动导航 · 快捷栏未通过相邻帧复核",
    "nav_tracker":"活动导航 · 已排除左侧任务说明",
    "brew_read":"咖啡 · 重新核对订单与已选材料",
    "brew_bean":"咖啡 · 订单的咖啡豆未分清",
    "brew_slot":"咖啡 · 第二格的杯型或配料未分清",
    "brew_marks":"咖啡 · 等待当前订单与已选材料一致",
    "brew_parts":"咖啡 · 配料货架等待重读",
    "brew_first_mix":"咖啡 · 没有本局配料架时识别到第二格配料，换页核实",
    "brew_dual":"咖啡 · 本局双按钮结算已核价",
    "brew_triple":"咖啡 · 本局三按钮结算已核价",
    "brew_mix":"咖啡 · 第二格是配料，在配料货架重新核实",
    "brew_orders":"咖啡 · 尚未选料，继续核对当前首单",
    "brew_pause":"咖啡 · 只暂停重读当前订单，不退出营业",
    "brew_resume":"咖啡 · 已处理暂停或结束询问，核对原局",
    "brew_wait":"咖啡 · 停止选料，等原局自然结算",
    "brew_finish":"咖啡 · 已到原局结算，准备核实报价",
    # 只保存核号方式与结果枚举。不得把匿名代号、位数、数字、OCR 原文或左下角截图写入反馈。
    "ac_read":"账号 · 正在核对左下角编号",
    "ac_layout":"账号 · 前缀或整行字形未读全",
    "ac_width":"账号 · 末位边界或整行长度尚不明确",
    "ac_faint":"账号 · 局部文字清晰度不足",
    "ac_parts":"账号 · 不同区域的读数未能互相印证",
    "ac_single":"账号 · 只有单帧可用，仍需连续两帧",
    "ac_move":"账号 · 按下前目标变化，重新定位",
    "ac_sent":"账号 · 已发送切页操作，等待新页面",
    "ac_training":"账号 · 已核实历练页，重新读号",
    "ac_roam":"账号 · 已核实城中漫游，重新读号",
    "ac_menu":"账号 · 已核实主菜单",
    "ac_city":"账号 · 已核实空闲城市，重新读号",
    "ac_agenda":"账号 · 已核实其他待办页，重新读号",
    "ac_transition":"账号 · 尚未看清换页结果，未重复操作",
    "ac_hold":"账号 · 没有下一处可靠入口，留在当前页补读",
    "ac_corner":"账号 · 已用独立窄框核对完整编号",
    "ac_stable":"账号 · 已连续两帧读清，继续核对计划和账本",
    "ac_conflict":"账号 · 读数或已绑定的账号不一致，未改绑",
    "ac_data":"账号 · 本机记录无法核实，原数据已保留",
    "ac_missing":"账号 · 当前步骤未连续读清，未借用历史账号",
    "ac_limit":"账号 · 本轮补读后仍未确认归属",
    "ac_temp":"体力 · 已读到数值，未核实归属，仅作显示",
    "ac_meter":"体力 · 核号后原读数失效，重新读取历练页",
    "ac_clock":"体力 · 核号时画面变化，未打开补充页，回历练重新取数",
    # 只记阶段和发出状态。不记录实际按键、画面、目标名称或原始异常。
    "bt_entry":"战斗 · 核实本场倒计时、目标和模式",
    "bt_ready":"战斗 · 准入通过，尚未出手",
    "bt_before":"战斗 · 临按画面变化，已撤回未发出的动作",
    "bt_first":"战斗 · 已发出本场首个动作",
    "bt_missing":"战斗 · 已松手，重新核对本场目标",
    "bt_panel":"战斗 · 发现中央遮挡，停手检查",
    "bt_pause":"战斗 · 核实了继续或返回战斗按钮",
    "bt_back":"战斗 · 已重新读到本场目标",
    "bt_finished":"战斗 · 已核对本场离场状态",
    # 只区分牌局的动作、重读原因和恢复结果。不记玩家身份、牌面、原始文字、坐标或截图。
    "vt_play":"红藤 · 已提交出牌，尚未核实计分",
    "vt_drop":"红藤 · 已提交弃牌，等待补牌",
    "vt_score":"红藤 · 等待计分或下一手",
    "vt_same":"红藤 · 上一手尚未推进，没有再按",
    "vt_table":"红藤 · 补读牌面、次数和分数",
    "vt_deal":"红藤 · 选牌前发牌变化，重新计算",
    "vt_dark":"红藤 · 过场暂时无图，丢弃旧帧",
    "vt_tail":"红藤 · 教学区还有孤立文字，等待新画面，未代点",
    "vt_guide":"红藤 · 已点击本页核实过的教学关闭按钮",
    "vt_glint":"红藤 · 横幅或桌边按钮尚未读全",
    "vt_switch":"红藤 · 两帧页面不同，重新判断去向",
    "vt_position":"红藤 · 继续按钮位置有变化，重新定位",
    "vt_before":"红藤 · 按下前页面变化，本次导航或教学点击未发出",
    "vt_slow":"红藤 · 计分或换页较慢，降低频率继续观察",
    "vt_table_ok":"红藤 · 已重新核实可操作的手牌",
    "vt_win":"红藤 · 已点击小回合胜利页的继续位置",
    "vt_next":"红藤 · 已点击下一回合",
    "vt_start":"红藤 · 已点击回合开始页的继续位置",
    "vt_end":"红藤 · 已转到胜负或结算页，未代领",
    "vt_prompt":"红藤 · 出现确认或资源提示，未代选",
    "vt_limit":"红藤 · 已到整局时限，保留本局",
    # 大厅只写固定阶段名，区分未按下、已点卡、已点挑战和列表实读。不写原始画面文字或账号信息。
    "vl_read":"红藤 · 重读大厅角色、解锁条件和挑战入口",
    "vl_focus":"红藤 · 暂停输入，等待绑定的游戏回到前台",
    "vl_retry":"红藤 · 按下前目标变化，已撤销旧落点",
    "vl_switch":"红藤 · 已点角色，等待展开",
    "vl_wait":"红藤 · 切换尚未核实，不再点旧卡",
    "vl_open":"红藤 · 两帧已核实展开角色",
    "vl_columns":"红藤 · 邻牌与三关进度一致，待列表核实阿芙",
    "vl_enter":"红藤 · 已点挑战，等待关卡选择",
    "vl_list":"红藤 · 列表尚未读全，未重复点挑战",
    "vl_room":"红藤 · 关卡列表已核实目标角色",
    "vl_limit":"红藤 · 大厅核实超时，保留当前页",
    "rw_wait":"等待战后宝箱或领奖交互",
    "rw_reuse":"沿用同场刚核实的战后奖励证据",
    "rw_unseen":"未核实战后标记，未继续寻路",
    "rw_scene":"等待战后场景稳定",
    "rw_missing":"未见宝箱或领奖交互，停步补读",
    "rw_ambiguous":"奖励标记或交互未区分，原地重新辨认",
    "rw_choices":"奖励行旁还有其他交互，等画面稳定再定位",
    "rw_text":"奖励提示缺字或读数偏低，已在 F 键右侧局部补读",
    "rw_similar":"同排 F 键和近似领奖文字相符，按普通交互处理",
    "rw_repress":"选项未展开且原场提示仍在，补按一次 F",
    "rw_failed":"补按后仍在原场，交给副本退出重进",
    "rw_moving":"候选标记仍在变化，等待连续两帧确认",
    "rw_chest":"已连续确认宝箱标记",
    "rw_ring":"已定位奖励光圈",
    "rw_ring_wait":"等待周本光圈或领奖交互",
    "rw_focus":"前台变化，放弃旧方向并重新定位",
    "rw_turn":"准备原地转镜",
    "rw_fine":"多次扫到同一方向或仍未对准，缩短本次转镜",
    "rw_turned":"转镜完成，重新观察",
    "rw_recheck":"转镜中目标或视角变化，重新观察",
    "rw_move":"准备短步靠近奖励，发送待核实",
    "rw_moved":"靠近动作已发出，停步复核",
    "rw_move_retry":"本次移动未发出，重新定位",
    "rw_stalled":"靠近无进展，重新确认方向",
    "rw_turn_limit":"转镜次数已达上限，未对准奖励",
    "rw_step_limit":"靠近已达步数上限，未交互",
    "rw_time_limit":"寻找奖励已达时间上限，停止移动",
    "rw_back":"已短步退开，重新观察光圈",
    "rw_prompt_wait":"停步等待领奖交互稳定",
    "rw_prompt":"已核实唯一的领奖交互",
    "rw_arrived":"已到奖励点，未打开选项、未领取",
    "rw_shift":"未确认稳定的领奖提示，交互未发出",
    "rw_retry":"交互未发出，重新核实目标",
    "rw_retry_stop":"不再符合原地重试条件，停止交互",
    "rw_lost":"未找到原标记，停止移动",
    "rw_check":"重新核对原副本和未领奖励",
    "rw_reprobe":"本场奖励原地复核一轮，未移动或交互",
    "rw_dark":"本轮未取得清晰画面",
    "rw_world_wait":"探索快捷栏尚不完整",
    "rw_conflict":"战后仍有其他交互或确认提示",
    "rw_cover":"交互栏或中央画面仍在变化",
    "rw_empty":"已连续确认探索画面，本轮没有可见奖励",
    "rw_blocked":"原场次或重进条件未通过，未重进",
    "rw_obstructed":"未能确认稳定战后场景，未重进",
    "rw_budget":"剩余时间不足，未重进",
    "rw_found":"原标记已重新出现，继续定位",
    "rw_return":"返回原关原阶，优先找回原奖励",
    "rw_approach_return":"重新传送后找到原奖励标记，继续靠近",
    "rw_resumed":"已接回原场奖励，未重打",
    "rw_replayed":"原关重打结束，重新核实奖励",
    "rw_reobserve":"已核实原窗，清除旧画面后继续观察原场",
    "trial_resume":"奖励点已核实，返回试跑流程",
    "estate_recheck":"地产说明缺字，等待完整页面，不重复收取",
    "estate_wait_title":"地产栏已出现，等左上标题读稳，暂不操作",
    "rw_open":"准备打开奖励选项，发送待核实",
    "rw_opened":"交互已发出，等待奖励选项",
    "rw_offer":"已读到奖励选项，尚未领取",
    "rw_price":"等待核实本次领取报价",
    "rw_submit":"准备提交领取，发送待核实",
    "rw_unsent":"领取未发出",
    "rw_sent":"领取已发出，等待成功回执",
    "rw_received":"已核实本次成功回执",
    "rw_unconfirmed":"回执未核实，保留待核记录、未重复领取",
    "rw_notice":"结算出现其他提示，保留待核记录、未重复领取",
}
# 采用两条实际控件截图，每条只保留已确认标签中心周围的 44 像素高窄带。
# 280 像素宽足够完整显示阶段标题。始终从全黑底开始，杜绝保存聊天、玩家名或编号所在的整页。
_WIDTH,_STRIP=280,44
_HEIGHT=2*_STRIP
_SIZE=_WIDTH*_HEIGHT*3
# 区域均是国服 1920×1080 客户区现有页面判定框。第一条为标题，第二条为页签或动作。
# 框只用于检查标签中心，实际保存的范围还受文字长度、其他文字和页面类型限制。
_DAILY=((("待办事项",),(65,20,245,65)),(("城中漫游",),(65,66,245,125)))  # field.daily_back
_STAGE=((("阶段计划",),(90,30,235,100)),(("已完成阶段事项",),(611,128,819,184)))  # stages.read
_COFFEE=((("咖啡工坊",),(75,26,252,103)),(("日常营业",),(80,92,252,164)))  # barista._listing
_ORDER=((("选择咖啡豆","添加咖啡豆","选择配料","添加配料","选择调料","咖啡豆","基础配料选择"),(1260,55,1880,236)),
        (("杯型","糖浆"),(1410,351,1530,430)))  # 仅记录材料架两行，不找空格控件。
_AREAS={"daily_claim":_DAILY,"daily_back":_DAILY,"training":_DAILY,
        "stage_claim":_STAGE,"stage_back":_STAGE,"coffee_select":_COFFEE,
        "coffee_back":_COFFEE,"coffee_play":_ORDER}
# 即使底层仍有旧页面，也不接收敏感界面、对话框、支付、输入、社交和邮件。
_DENY=("登录","登出","验证","密码","隐私","账号","实名","扫码","二维码","短信","手机","充值",
       "购买","支付","付款","结算","是否","确认","确定","取消","补充","兑换","重试","断线","更新资源",
       "月卡","通行证","订单号","好友","聊天","私信","私聊","邮箱","邮政","昵称","个人资料","UID")


def _enabled(history):
    """仅当当前运行 history 明确允许两类本机记录、具备已确认的输入版本时返回真。"""
    prefs=history._prefs
    return (prefs.save_runs is True and prefs.save_events is True and prefs.read_only is False
            and bool(prefs.approved))


def failure(history,error):
    """根据本轮异常 error 更新 history 的固定分类，无返回值。屏蔽隐私相关错误时一并放弃局部图。"""
    try:
        if not _enabled(history):
            return
        # 绝不转写整个异常或调用自定义格式化方法，外部系统错误也不检查路径和文件名。
        code="local" if isinstance(error,OSError) else "other"
        if code=="other" and error.args and type(error.args[0]) is str:
            message=error.args[0][:512]
            code=next((key for key,words in _GROUPS if any(w in message for w in words)),"other")
        history._feedback_cause=code
        if code not in ("screen","limit","loading"):
            history._feedback_image=None
    except Exception:
        # 不能让诊断过程替换业务首因，更不能因分类失败而留下图像。
        history._feedback_image=None


def _controls(page,frame,areas):
    """在已核实 page 的同一帧 frame 中按 areas 抠出两条控件，返回不可变 RGB 字节或空。"""
    # 先断开原图回查源，连安全筛选也只用此帧已有标签，不能为诊断重新识字。
    from modules.control.vision import position,vision
    page=vision.Page(tuple(page.labels))
    text=page.text
    if (any(word in text for word in _DENY)
            or any(re.search(r"\d{6,}|@|https?://",label.text,re.I) for label in page.labels)
            or page.safe().blocking_notice()):
        return None
    import numpy as np
    _,uid_top,uid_right,_=position.UID_MASK
    strip=np.zeros((_HEIGHT,_WIDTH,3),dtype=np.uint8)
    for index,(names,box) in enumerate(areas):
        # 诊断附件只接受白名单原文，不能将模糊归一的标题当成原始控件导出。
        item=page.exact(names,box)
        if not item or not .80<=item.confidence<=1 or not item.bounds or item.sample is not None:
            return None
        # 按实测文字框原样抠取，四周补黑。不再用固定字宽和采样中心推断整行。
        left,top,right,bottom=item.bounds
        width,height=right-left,bottom-top
        # 附件尺寸是上限。只接纳一行控件，拒绝疑似粘连了其他内容的异常宽框。
        allowed_width=min(_WIDTH,max(26,height)*len(item.text)+16)
        # 长行的中心可能落在裁框外，但边缘文字仍会混入控件预览。
        def overlaps(other):
            if other is item:
                return False
            if left-12<=other.x<=right+12 and top-6<=other.y<=bottom+6:
                return True
            if not other.bounds:
                return False
            x,y,u,v=other.bounds
            return x<right and u>left and y<bottom and v>top

        if (left<0 or top<0 or right>1920 or bottom>1080 or left<uid_right and bottom>uid_top
                or not (0<width<=allowed_width and 0<height<=_STRIP) or any(map(overlaps,page.labels))):
            return None
        x=(_WIDTH-width)//2
        y=index*_STRIP+(_STRIP-height)//2
        strip[y:y+height,x:x+width]=frame[top:bottom,left:right,::-1]
    return strip.tobytes()


def observe(ctx,frame,page):
    """接收输入看护已核实的同帧页面 page 和游戏帧 frame。ctx 只作来源验证，至多暂存一张局部图。"""
    history=vars(ctx).get("run_record")
    if history is None:
        return
    # 先作废上一次候选。新页不在白名单或开关关闭时不截取任何像素。
    history._feedback_image=None
    from modules.control import desktop
    from modules.control.vision import vision
    try:
        if (not _enabled(history) or history._prefs.save_feedback_image is not True
                or history._prefs is not ctx.preferences or ctx.phase not in _AREAS
                or history._stage!=ctx.phase or ctx.stop.is_set() or not ctx.writable
                or vars(ctx).get("_watch") is None or vars(ctx).get("_monthly") is not None
                or vars(ctx).get("_account_pages")
                or ctx.focus_pending.is_set() or ctx.frame_epoch!=ctx.focus_epoch
                or ctx._frame is not frame or frame.flags.writeable or frame.shape!=(1080,1920,3)
                or frame.dtype.name!="uint8" or frame[1035:,:420].any()):
            return
        # 即使小通知在保存之前消失，也不能把其覆盖过的采样附入反馈。
        from modules.recovery import incidents
        if not incidents.frame_clear(ctx,frame):
            return
        # 有待结凭据只允许制作中的固定订单控件，禁止经过任何报价、确认或领奖页。
        if vars(ctx).get("_payment") is not None and ctx.phase!="coffee_play":
            return
        rgb=_controls(page,frame,_AREAS[ctx.phase])
        if (rgb and ctx._frame is frame and not ctx.stop.is_set()
                and ctx.frame_epoch==ctx.focus_epoch and not ctx.focus_pending.is_set()):
            history._feedback_image=(ctx.phase,time.monotonic(),rgb)
    except desktop.Stopped:
        raise
    except vision.ResourcePrompt:
        # 敏感页仅拒绝选作反馈，页面是否允许操作仍由业务和输入看护独立判断。
        return
    except Exception as error:
        # 采样自身异常也走首错槽。尚未通过脱敏筛选，不能把整张业务图当成反馈附件。
        history._feedback_image=None
        history._feedback_warning=True
        watch=vars(ctx).get("_watch")
        if watch is not None and watch.ctx is ctx and not ctx.stop.is_set():
            watch.note_block("exception",frame,error,text_only=True)


def _directory(path,*,missing=False):
    """核验 path 所在目录及全部父目录，拒绝重定向、网络盘或设备路径。仅首次存档可缺最后一级。"""
    if (not path.is_absolute() or not re.fullmatch(r"[A-Za-z]:",path.drive)
            or ".." in path.parts or os.path.isreserved(path)
            or ctypes.windll.kernel32.GetDriveTypeW(path.anchor)!=3):
        raise ValueError("请选择本机固定磁盘的普通目录")
    # 3 即 Windows 固定磁盘。逐层拒绝重解析点，避免祖先目录把本地文件引到其他位置。
    for folder in (*reversed(path.parents),path):
        try:
            info=folder.lstat()
        except FileNotFoundError:
            if missing and folder==path:
                continue
            raise
        if not stat.S_ISDIR(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("目录存在重定向，未使用")
    if path.resolve()!=path:
        raise ValueError("记录路径已变化")


def _save(row):
    """把通过校验的单轮 row 追加到固定文件，拒绝过长行、缺尾、链接及超额文件，不覆盖旧数据。"""
    data=(json.dumps(row,ensure_ascii=True,separators=(",",":"))+"\n").encode("ascii")
    if len(data)>_EACH:
        raise ValueError("反馈记录过长")
    _directory(_FILE.parent,missing=True)
    state_paths.prepare(_FILE,write=True)
    _directory(_FILE.parent)
    try:
        info=_FILE.lstat()
    except FileNotFoundError:
        info=None
    if info is not None:
        if (not stat.S_ISREG(info.st_mode) or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or info.st_nlink!=1 or info.st_size+len(data)>_TOTAL):
            raise ValueError("反馈文件已满或不可用")
        if info.st_size:
            with _FILE.open("rb") as src:
                if not os.path.samestat(info,os.fstat(src.fileno())):
                    raise ValueError("反馈记录变化")
                src.seek(-1,os.SEEK_END)
                if src.read(1)!=b"\n":
                    raise ValueError("旧记录不完整")
    # 调用点在桌面任务互斥内、看护释放后。统一追加函数会再次检查路径、文件句柄和容量。
    state_paths.append(_FILE,data,_TOTAL,durable=False)


def reward(ctx,code):
    """保留原奖励记录入口，按控制器 ctx 和固定代号 code 暂存步骤，无返回值。"""
    detail(ctx,code)


def detail(ctx,code,*,when=None):
    """记录固定步骤。进城按下传入实际发送时刻，避免把松手和提示刷新时间算入间隔。"""
    try:
        history=vars(ctx).get("run_record")
        if (history is None or history._ended or type(code) is not str or code not in _DETAILS
                or not _enabled(history)):
            return
        # 与原阶段共用同一时钟和有上限的队列。轮询期间连续相同的状态只保留开始时刻。
        steps=history._feedback_steps
        if steps and steps[-1][1]==code:
            return
        from modules.management.orchestration import run_history
        stamp=time.monotonic() if when is None else when
        elapsed=min(run_history.MAX_SECONDS*1000,max(0,int((stamp-history._start)*1000)))
        from modules.recovery import run_trace
        run_trace.put(history,"步骤",{"具体阶段":_DETAILS[code],"编号":code},ctx=ctx,now=stamp,origin=True)
        if steps and elapsed<steps[-1][0]:
            # 进城按下时间可能早于松键期间已送到的阶段。按真实时刻插入，满队列只舍最早一步。
            ordered=list(steps)
            ordered.append([elapsed,code])
            ordered.sort(key=lambda item:item[0])
            steps.clear()
            steps.extend(ordered)
        else:
            steps.append([elapsed,code])
        history._feedback_count+=1
    except Exception:
        # 反馈异常只能标明缺口。不得阻断看护、松键和回执核对。
        from modules.recovery import run_trace
        run_trace.gap(vars(ctx).get("run_record"))


def event(history,result,now):
    """接入 Run._emit。用单调时刻 now 保存 history 的固定阶段和结果 result，仅结束时落盘，无返回值。"""
    from modules.management.orchestration import run_history
    try:
        if not _enabled(history):
            return
        if result=="started":
            # 只存当前任务标识和一份本地起点，列表装满后继续记录最新的故障过程。
            history._feedback_start=datetime.now().strftime(_TIME)
            history._feedback_steps=deque(maxlen=_STEPS)
            history._feedback_first=history._stage
            history._feedback_count=0
            return
        stage=run_history.stage_key(history._stage)
        elapsed=min(run_history.MAX_SECONDS*1000,max(0,int((now-history._start)*1000)))
        history._feedback_steps.append([elapsed,stage])
        history._feedback_count+=1
        if result not in run_history.TERMINAL:
            return
        # 每轮只有一个终态，原始图只在内存中按固定区域裁过一次。过期、阶段变化或正常停止均不附图。
        image=None
        snap=vars(history).get("_feedback_image")
        history._feedback_image=None
        # 有计划项跳过也可以正常结束。跳过已在运行结果中单列，不误报异常或附上控件图。
        reason=("none" if result in ("ok","skipped","remaining","remaining_skipped")
                else vars(history).get("_feedback_cause","other"))
        # 20 秒覆盖常用的页面切换等待。图案不作为故障发生瞬间的证据，预览标明它是最近的安全控件。
        if (result in _FAULTS and reason in ("screen","limit","loading") and snap
                and history._prefs.save_feedback_image is True and stage==snap[0]
                and 0<=now-snap[1]<=20 and len(snap[2])==_SIZE):
            image=base64.b64encode(snap[2]).decode("ascii")
        from modules.recovery import run_trace
        trace=run_trace.finish(history,result)
        row=dict(version=version_info.PRODUCT,started=history._feedback_start,task=history._task,
                 first=history._feedback_first,omitted=history._feedback_count-len(history._feedback_steps),
                 steps=list(history._feedback_steps),result=result,reason=reason,image=image)
        if trace:
            row["trace"]=trace
        _validate(row)
        _save(row)
    except Exception:
        # 独立的失败提示不得改变看护结论或原运行日志的写入条件。
        history._feedback_warning=True


@dataclass(frozen=True,repr=False)
class Report:
    """一份只供手动预览和导出的内存快照。caption 为列表标题，text 为全文，pixels 为可选的定长局部图。"""
    caption:str
    text:str
    pixels:bytes|None
    # 来自已验证的结构化终态，不靠解析界面文案找失败轮次。仅用于本机选择和默认文件名。
    problem:bool
    stamp:str
    trace:dict|None=None


def _validate(row,*,history=False):
    """复核 row 的全部结构、枚举和长度。返回固定尺寸 RGB 字节或空；不接受额外字段。"""
    from modules.management.orchestration import run_history
    from modules.recovery import run_trace
    if (type(row) is not dict or set(row)-{"trace"}!={"version","started","task","first","omitted","steps",
                                          "result","reason","image"}
            or "trace" in row and not run_trace.valid_meta(row["trace"])
            or type(row["version"]) is not str or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3}){2}(?:-beta\.[0-9]{1,3})?",row["version"])
            or type(row["started"]) is not str or len(row["started"])!=19
            or datetime.strptime(row["started"],_TIME).strftime(_TIME)!=row["started"]
            or not run_history.task_name(row["task"],history=history)
            or run_history.stage_key(row["first"],history=history)!=row["first"]
            or type(row["steps"]) is not list or not 1<=len(row["steps"])<=_STEPS
            or type(row["omitted"]) is not int or not 0<=row["omitted"]<=run_history.MAX_SECONDS
            or row["result"] not in run_history.TERMINAL or row["reason"] not in _REASONS):
        raise ValueError("反馈字段不匹配")
    previous=0
    # 只扩展中间步骤的固定名单。首末始终是真实任务阶段，图片与终态仍按原来的条件校验。
    for index,step in enumerate(row["steps"]):
        if (type(step) is not list or len(step)!=2 or type(step[0]) is not int
                or not previous<=step[0]<=run_history.MAX_SECONDS*1000
                or type(step[1]) is not str
                or (run_history.stage_key(step[1],history=history)!=step[1]
                    and (index==len(row["steps"])-1 or step[1] not in _DETAILS))):
            raise ValueError("反馈步骤不可用")
        previous=step[0]
    image=row["image"]
    if image is None:
        return None
    if (row["result"] not in _FAULTS or row["reason"] not in ("screen","limit","loading")
            or row["steps"][-1][1] not in _AREAS or type(image) is not str):
        raise ValueError("反馈截图与任务不符")
    pixels=base64.b64decode(image,validate=True)
    if len(pixels)!=_SIZE:
        raise ValueError("反馈截图尺寸不符")
    return pixels


def _report(row):
    """从读回的 row 重建中文 Report。全部说明查固定表，不直接展示文件原文。"""
    from modules.management.orchestration import run_history
    # 旧入口只在只读回看时接受，不扩大提交、阶段登记或截图许可。
    pixels=_validate(row,history=True)
    task=run_history.task_name(row["task"],history=True)
    result=run_history.RESULTS[row["result"]]
    stamp=row["started"]
    ms,stage=row["steps"][-1]
    caption=f"{stamp}    {task} · {result}"
    lines=[f"49号女仆  {row['version']}    {task}",f"开始时间  {stamp}（本机时间）",
           f"运行结果  {result}    用时 {ms/1000:.3f} 秒",f"最后阶段  {run_history.stage_name(stage)}",
           f"异常分类  {_REASONS[row['reason']]}","","运行步骤（从任务开始计时）",
           f"  0.000 秒    {run_history.stage_name(row['first'])} · 开始"]
    if row["omitted"]:
        lines.append(f"  早期有 {row['omitted']} 条阶段变化未保留")
    for index,(tick,key) in enumerate(row["steps"][:-1]):
        # 只计算相邻两条的时间差，包含期间的画面复查与等待，不能当成按键持续时间。
        name=_DETAILS.get(key) or run_history.stage_name(key)
        interval=row["steps"][index+1][0]-tick
        suffix=f"（至下一条 {interval/1000:.3f} 秒）" if key in _DETAILS else ""
        lines.append(f"  {tick/1000:.3f} 秒    {name}{suffix}")
    lines.append(f"  {ms/1000:.3f} 秒    {run_history.stage_name(stage)} · {result}")
    # 手动停止与 F9 不算故障。即使触发急停，确实存在待核账或松键告警的轮次仍须保留。
    # 看护拒绝未核实画面（例如旧版红藤）会写 stopped + screen。只收明确异常，旧版未知停止
    # 可能来自手动取消，留给玩家预览选择。新分类未经审阅不会自动获得快捷导出资格。
    issue=(row["result"] in _FAULTS and not (row["result"]=="failed" and row["reason"]=="cancel")
           or row["result"]=="stopped" and row["reason"] in (
               "focus","guard","version","local","exit","launch","screen","loading","limit","receipt","cost",
               "owner","owner_read","owner_changed","owner_store"))
    meta=row.get("trace")
    if meta:
        lines[5:5]=[f"详细事件  {meta['events']} 条    关联现场  {meta['notes']} 份    原图  {meta['images']} 张",
                    f"本轮编号  {meta['id']}"]
        if meta["lost"]:
            lines.insert(5,f"注意  有 {meta['lost']} 条明细未写入。")
    else:
        lines.insert(5,"本轮没有逐条明细索引，仅能导出已有步骤。")
    return Report(caption,"\n".join(lines)+"\n",pixels,issue,datetime.strptime(stamp,_TIME).strftime("%Y%m%d-%H%M%S"),meta)


def recent():
    """只读最近 300 条完整记录，返回从新到旧的反馈清单、文件是否接近容量、是否有条目跳过。"""
    from modules.management.orchestration import run_history
    try:
        _directory(_FILE.parent)
        state_paths.prepare(_FILE,write=False)
        info=_FILE.lstat()
    except FileNotFoundError:
        return [],False,False
    if (info.st_size>_TOTAL or not stat.S_ISREG(info.st_mode) or info.st_nlink!=1
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError("反馈文件无法核实")
    # 从末尾向前分块寻找换行，限制内存。只读取普通本机文件，不访问账本、旧截图目录或其他文件。
    with _FILE.open("rb") as src:
        if not os.path.samestat(info,os.fstat(src.fileno())):
            raise ValueError("记录文件发生变化")
        start=info.st_size
        chunks=[]
        breaks=0
        # 每次至多读 64 KiB，至少覆盖最近的完整记录以及遇到的部分首行。
        while start and breaks<=_RECENT:
            count=min(start,64*1024)
            start-=count
            src.seek(start)
            chunk=src.read(count)
            if len(chunk)!=count:
                raise ValueError("读取反馈时发生变化")
            chunks.append(chunk)
            breaks+=chunk.count(b"\n")
        if os.fstat(src.fileno()).st_size!=info.st_size:
            raise ValueError("反馈容量发生变化")
    lines=b"".join(reversed(chunks)).rsplit(b"\n",_RECENT+1)
    skipped=bool(lines[-1])
    reports=[]
    for raw in reversed(lines[:-1][- _RECENT:]):
        try:
            if not raw or len(raw)>=_EACH:
                raise ValueError("反馈记录行过长")
            reports.append(_report(json.loads(raw.decode("ascii"),object_pairs_hook=run_history._fields)))
        except (TypeError,ValueError,RecursionError,OverflowError):
            skipped=True
    return reports,info.st_size+_EACH>_TOTAL,skipped


def png(report):
    """将 report 的定长 RGB 控件截图写成无元数据 PNG 内存字节。预览和导出共用这一实现。"""
    if type(report) is not Report or type(report.pixels) is not bytes or len(report.pixels)!=_SIZE:
        raise ValueError("当前记录没有可预览的局部图")

    def chunk(kind,data):
        """按 PNG 标准封装 kind 和 data，返回长度、类型、内容以及完整性校验值。"""
        return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))

    # 固定 RGB 三通道，每通道 8 位；无隔行，每个扫描行使用 0 号过滤器。
    header=struct.pack(">IIBBBBB",_WIDTH,_HEIGHT,8,2,0,0,0)
    stride=_WIDTH*3
    raw=b"".join(b"\0"+report.pixels[i:i+stride] for i in range(0,_SIZE,stride))
    return (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR",header)+chunk(b"IDAT",zlib.compress(raw))+chunk(b"IEND",b""))


def select_context(reports,index,scope):
    """报告按写入时间倒序。导出按实际执行顺序，不猜测旧档或其他任务的关联关系。"""
    if not 0<=index<len(reports):
        raise ValueError("当前记录已变化")
    selected=reports[index]
    if scope=="group":
        if selected.trace:
            items=[r for r in reports if r.trace and r.trace["group"]==selected.trace["group"]]
        else:
            items=[selected]
    elif scope=="recent":
        items=list(reports[:_RECENT])
    elif type(scope) is int and scope in (1,10,30,100):
        items=list(reports[index:index+scope])
    else:
        raise ValueError("未识别的反馈范围")
    return tuple(reversed(items))


def _event_text(row):
    """格式化固定字段。相对毫秒来自单调时钟，系统时间仅用于和其他日志对照。"""
    def show(v):
        return ("是" if v else "否") if type(v) is bool else str(v)
    fields=" · ".join(f"{k} {show(v)}" for k,v in row["详情"].items())
    suffix="　现场 "+row["关联现场"] if row["关联现场"] else ""
    return (f"{row['相对毫秒']/1000:11.3f} 秒　{row['阶段']}　{row['事件']}　{fields}{suffix}\n")


def _write_events(archive,folder,item,gaps):
    """一次只处理一轮。原件不能核实就写缺口，绝不拿最近一张图或其他轮次的记录替代。"""
    from modules.recovery import run_trace
    refs=[]
    meta=item.trace
    if not meta:
        gaps.append(folder+"只有历史步骤，旧记录没有关联事件和现场索引。")
        return 0,refs
    if meta["lost"]:
        gaps.append(folder+f"生成记录时有 {meta['lost']} 条明细未能保存。")
    count=0
    # 完成校验后才写两种格式，避免半轮的有效前缀被当成整轮。内存上限取决于单轮上限，与选中轮数无关。
    data=io.BytesIO()
    log=io.BytesIO()
    log.write((item.caption+"\n以下为相对启动时间，以实际记录顺序排列。准备输入、已发出、结果确认分别记录。\n\n").encode("utf-8-sig"))
    try:
        for row,ref in run_trace.read(meta,item.stamp):
            if ref:
                refs.append(ref)
            elif row['事件']=="现场":
                gaps.append(folder+f"第 {row['顺序']} 条现场仅留有事件，未取得现场文件。")
            log.write(_event_text(row).encode("utf-8"))
            data.write((json.dumps(row,ensure_ascii=False,separators=(",",":"))+"\n").encode("utf-8"))
            count+=1
    except (ValueError,OSError,OverflowError,TypeError,RecursionError,RuntimeError):
        gaps.append(folder+"明细文件缺失、过长或与生成时的内容不符。已保留运行步骤。")
        return 0,[]
    if len(refs)!=meta["notes"] or sum(bool(v[2]) for v in refs)!=meta["images"]:
        gaps.append(folder+"关联现场索引与生成时的数量不符。")
    archive.writestr(folder+"运行明细.txt",log.getvalue())
    archive.writestr(folder+"运行事件.jsonl",data.getvalue())
    return count,refs


def export(target,report,*,image=False,context=(),scenes=False):
    """仅导出明确选择的轮次。默认含详细文字，完整现场图与预览控件图各自独立授权。"""
    from modules.recovery import run_trace
    items=context or (report,)
    if (type(report) is not Report or type(image) is not bool or type(scenes) is not bool
            or type(items) is not tuple or not 1<=len(items)<=_RECENT or any(type(x) is not Report for x in items)
            or sum(x is report for x in items)!=1 or len({id(x) for x in items})!=len(items)):
        raise ValueError("必须先核实所选反馈范围")
    path=Path(target)
    if path.suffix.lower()!=".zip" or os.path.isreserved(path) or not path.stem:
        raise ValueError("请选择本机 ZIP 新文件")
    _directory(path.parent)
    if path.is_symlink() or path.resolve()!=path or os.path.lexists(path):
        raise ValueError("目标已存在或发生重定向")
    clip=png(report) if image else None
    gaps=[]
    overview=["49号女仆 · 本机排查记录",f"定位记录　{report.caption}",f"共 {len(items)} 轮，按实际写入顺序从早到晚排列。",
              "定位记录的运行步骤只存根目录一份。其他轮次的运行步骤在各自子目录，路径见运行索引。",
              "以相对毫秒和任务顺序定位。明细中的本机估时按开始时刻换算，可能相差不到一秒。",
              "按下和松开仅描述脚本动作。是否生效以画面回读和回执为准。",
              "现场图为首次判定时的画面。控件局部图可能更早，不可作为当时报错画面。",
              "保存时已过滤账号信息。分享前请本人复核文字和图片。",""]
    total=notes=photos=available=0
    index=[]
    with path.open("xb") as dest:
        _directory(path.parent)
        info=os.fstat(dest.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or not os.path.samestat(info,path.lstat())
                or path.resolve()!=path):
            raise OSError("反馈文件位置发生改变")
        with zipfile.ZipFile(dest,"w",compression=zipfile.ZIP_DEFLATED,compresslevel=4) as archive:
            archive.writestr("运行步骤.txt",report.text.encode("utf-8-sig"))
            if clip:
                archive.writestr("控件局部.png",clip)
            for number,item in enumerate(items,1):
                folder=f"{number:03d}-{item.stamp}/"
                # 保留定位记录的根目录入口。各轮明细和首错附件仍按原目录独立校验。
                steps_path=("" if item is report else folder)+"运行步骤.txt"
                if item is not report:
                    archive.writestr(steps_path,item.text.encode("utf-8-sig"))
                count,refs=_write_events(archive,folder,item,gaps)
                total+=count
                included=0
                for ref in refs:
                    available+=bool(ref[2])
                    for picture in (False,True):
                        if picture and not (ref[2] and scenes):
                            continue
                        name=folder+"报错现场/"+ref[0]+(".jpg" if picture else ".txt")
                        try:
                            content=run_trace.attachment(ref,picture)
                        except (OSError,ValueError,RuntimeError):
                            gaps.append(name+"　文件缺失或与原件不一致，未使用其他文件替代。")
                            continue
                        archive.writestr(name,content,compress_type=zipfile.ZIP_STORED if picture else zipfile.ZIP_DEFLATED)
                        if picture:
                            included+=1
                            photos+=1
                        else:
                            notes+=1
                overview.append(f"{folder}　{item.caption}　{count} 条明细　{len(refs)} 份现场索引　{included} 张图"
                                +("　← 定位记录" if item is report else ""))
                index.append({"目录":folder,"任务":item.caption,"定位记录":item is report,"需排查":item.problem,
                              "运行步骤":steps_path,
                              "批次":item.trace["group"] if item.trace else None,
                              "运行编号":item.trace["id"] if item.trace else None,
                              "事件":count,"关联现场":len(refs),"已附原图":included})
            overview+=["",f"共导出 {total} 条明细，{notes} 份现场记录，{photos} 张异常原图。",
                       "已选取本批可用现场图。" if scenes else f"未勾选现场图，{available} 张关联原图留在本机。",
                       f"另有 {len(gaps)} 项记录缺口，详见未收录说明。" if gaps else "所选范围内未发现文件缺口。"]
            archive.writestr("排查总览.txt",("\n".join(overview)+"\n").encode("utf-8-sig"))
            archive.writestr("运行索引.json",json.dumps(index,ensure_ascii=False,indent=2).encode("utf-8"))
            if gaps:
                archive.writestr("未收录说明.txt",("\n".join(gaps)+"\n").encode("utf-8-sig"))
        dest.flush()
        if (os.fstat(dest.fileno()).st_size!=dest.tell() or path.resolve()!=path
                or not os.path.samestat(info,path.lstat()) or path.lstat().st_nlink!=1):
            raise OSError("反馈文件大小或位置核对失败")
    return len(items),total,notes,photos,len(gaps)
