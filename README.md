<div align="center">

![49号女仆 · 女仆协会四十九号女仆阿芙为您服务](.github/maid49-header.svg?v=alf-7040501d)

**《白银之城》国服非官方桌面助手**　·　Windows x64　·　简体中文　·　单账号

[**下载 Windows 便携版**](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.5/Maid49-v0.8.0-beta.5-Windows-x64.zip)　｜　[全部版本](https://github.com/HeyAndLu/Maid49/releases)　｜　[使用说明](使用说明.md)　｜　[更新记录](notices/变更.md)　｜　[反馈问题](https://github.com/HeyAndLu/Maid49/issues/new?template=bug.yml)

</div>

本来只想让阿芙帮我收个房租。后来她学会了排日程、算体力，甚至坐上了红藤秘弈的牌桌。

**v0.8.0-beta.5 预发行版**　·　免费开源，不卖激活码，不收进群费。反馈 QQ 群 **809778002**。

> [!WARNING]
> 本项目由玩家制作，与游戏官方无隶属关系。[游戏服务协议](https://silverpalace.leyuansu.com/zh-cn/terms-of-service)第 6.3 条第 7 款限制未经授权的第三方软件的使用、制作和传播。自动操作可能带来账号处罚风险。
>
> 操作游戏时会占用前台键鼠。需要接管时按 **F9**，当前任务和待机一起取消。看到「待核对」先检查游戏余额和奖励，避免重复领取。

## 第一次使用

1. 从[本版发布页](https://github.com/HeyAndLu/Maid49/releases/tag/v0.8.0-beta.5)下载 `Maid49-v0.8.0-beta.5-Windows-x64.zip`，完整解压到新文件夹。普通玩家只需这一个包（约 90 MB），无需安装 Python。
2. 手动登录游戏，使用简体中文和默认键位，回到城市。把游戏客户区设为 **1920 × 1080**。
3. 双击 `49号女仆.exe`，到「安全与隐私」核对客户端和资源保护。第一次建议留在电脑前，只尝试一项。
4. 在「今日计划」核对账号及勾选。想先看副本怎么跑，打开「日常试跑」，取消免费领取、漫游和足迹，只选一个已开通快速移动的普通本。

> [!IMPORTANT]
> 日常试跑不会花体力、体力药或行程，也不领副本奖励。**勾选的免费奖励会实际领取。** 已生效月卡默认代领当日一份，需要关闭时，请在更新体力或执行任务前到「今日计划 → 免费领取」修改。

## 今天请阿芙帮什么忙？

| 想做的事 | 去哪里 | 需要留意 |
| --- | --- | --- |
| 收租、收邮件、领足迹 | 今日计划 | 免费领取集中设置，也可选阶段计划和侦探行令 |
| 看下一点什么时候恢复 | 体力与周常 | 体力每 6 分钟、行程每 24 分钟各恢复 1 点。空闲时只计时 |
| 刷材料、手法和行装 | 历练与战斗 | 可选日常筹备、潜质探索、手法积累和行装整顿。战斗默认简化 |
| 用掉后来恢复的体力 | 连续刷本 | 例如有 150 点，设为低于 30 点停止，不用药，最多可领 5 份普通奖励 |
| 先打周本 | 重案回顾 | 「永恒与瞬息」「告别与焚毁」合计每周 3 次，可自行分配。每次领奖用 60 点体力 |
| 补一点活跃 | 今日计划 → 空闲行程 | 新计划默认在活跃不足 100 时尝试咖啡第 1、3 关，每天合计最多 10 点行程 |
| 做咖啡、打牌 | 咖啡工坊、红藤秘弈 | 两项可以单独运行。红藤胜局的行程奖励需要另选 |
| 查上次卡在哪一步 | 安全与隐私 | 预览一轮记录，可选导出反馈包。故障局部图默认关闭 |

**只想免费领取？** 在「安全与隐私」开启资源保护并保存。取消普通本、周本和两个行程选项，关闭用药。今日计划最后仍会处理城中漫游和可领足迹。

**想用体力药？** 今日计划填的是本次最多用几瓶，连续刷本填的是至少留几瓶。连刷时填 0 可能用完库存。

### 哪些已经实际跑过

| 范围 | 当前进度 |
| --- | --- |
| 三关连续试跑 | 证人的裁决、护卫的刚韧、凶手的执意一阶连续打到领奖提示，再回城中漫游。没有打开副本奖励 |
| 恢复计时和急停 | 实测了体力、行程校时，以及城市探索中游戏捕获鼠标时的 F9 急停 |
| 仍在验证 | 完整跨日待机、旧版升级继承、自动用药、清空行程、部分角色轮换和周本实战 |

以上实测来自上一候选包。首发包的程序代码只调整了一个局部变量名，重新封装后已复核文件和编译结果。测试范围不代表所有账号、关卡和电脑都已覆盖。

<details>
<summary><strong>常见问题与更新</strong></summary>

### 打开地图后没有快速移动怎么办？

今日计划和日常试跑会核对地图，返回后跳过这行。开通快速移动后可以再试。单独连刷不会擅自换到别的本。

### 需要一直开着游戏吗？

单次运行结束后助手保留在桌面。可选的长期运行会在任务顺利完成后正常关游戏，等体力足够或北京时间 04:00 换日再尝试启动。登录、验证或游戏更新需要本人处理。长期运行和卡住后结束原游戏进程默认都关闭。

### 换版本会丢计划吗？

先退出旧助手，保留原有数据，新版解压到其他空目录。首次打开先核对账号、计划和待核对记录，不要同时运行两个版本。升级继承仍在验证，请保留旧版和数据备份。

### 助手会联网或上传截图吗？

每次打开助手会检查一次本项目的 GitHub 公开发行列表。之后可手动检查，下载和安装由你决定。反馈包只保存在本机，日志和图片不会自动发送。

</details>

## 反馈和建议

遇到问题先查[已有反馈](https://github.com/HeyAndLu/Maid49/issues)，再选 [报告问题](https://github.com/HeyAndLu/Maid49/issues/new?template=bug.yml) 或 [提个建议](https://github.com/HeyAndLu/Maid49/issues/new?template=suggestion.yml)。写明版本、分辨率、当时的页面和预期结果就很有帮助。

公开反馈请遮住 UID、昵称、私人路径和聊天信息。请勿提交密码、验证码、完整账本、原始日志或未经检查的反馈包。

<details>
<summary><strong>参与开发 · 源码运行与便携包构建</strong></summary>

[下载对应源码](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.5/Maid49-v0.8.0-beta.5-Source.zip)　·　[浏览本版代码](https://github.com/HeyAndLu/Maid49/tree/v0.8.0-beta.5)　·　[校验表](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.5/SHA256SUMS.txt)

从 [main.py](main.py) 和 [app.py](app.py) 看入口，任务调度在 [tasks.py](tasks.py) 和 [任务目录](devtools/job_catalog.py)。输入保护、独立松键与账目核对分别见 [input_guard.py](devtools/input_guard.py)、[input_release.py](devtools/input_release.py) 和 [receipts.py](devtools/receipts.py)。红藤策略见 [engine](engine/)。

在 Windows x64 使用含 Tk 的独立 CPython 3.14.7 安装，按 [requirements.txt](requirements.txt) 安装依赖。直接运行源码时没有桌面启动器的父进程保护。

```powershell
python -m pip install -r requirements.txt
python -IB -X utf8 main.py
```

制作便携包需要 .NET Framework 4.x 的 x64 C# 编译器。构建工具要求独立的基础解释器，不支持虚拟环境。请从全新的源码目录运行，产物和核查清单会写入 `dist`。

```powershell
python -IB -X utf8 devtools/package_portable.py --assemble --live-build
python -IB -X utf8 devtools/package_portable.py --verify
```

命令行执行免费日常须显式加 `--claim-free`，本次不代领月卡可加 `--skip-monthly`。普通红藤牌局仅在指定 `--vine-focus` 时允许失焦后等待，另加 `--focus-game` 可尝试自动切回。

</details>

## 许可与致谢

项目代码按 [GNU GPL 第 3 版](LICENSE) 提供，不作适销性或特定用途保证。作者提供免费下载，不限制许可证授予的权利。游戏名称、第三方素材和模型归各自权利人所有。

[来源与修改说明](notices/来源.md)　·　[第三方组件](notices/第三方组件.md)　·　[运行库说明](notices/运行库说明.md)　·　[红藤秘弈实战手册源文件](红藤秘弈实战手册.html)

---

由 **老夫不善言辞** · [HeyAndLu](https://github.com/HeyAndLu) 维护。感谢每一位告诉阿芙哪里走错了的朋友。
