<div align="center">

![49号女仆 · 女仆协会四十九号女仆阿芙为您服务](.github/maid49-header.svg?v=alf-7040501d)

**《白银之城》国服非官方桌面助手**　·　Windows x64　·　简体中文　·　单账号

[**下载 Windows x64 便携版**](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.11/Maid49-v0.8.0-beta.11-Windows-x64.zip)　｜　[预发行说明](https://github.com/HeyAndLu/Maid49/releases/tag/v0.8.0-beta.11)　｜　[使用说明](使用说明.md)　｜　[更新记录](notices/变更.md)　｜　[反馈问题](https://github.com/HeyAndLu/Maid49/issues/new?template=bug.yml)

</div>

本来只想让阿芙帮我收个房租。后来她学会了排日程、算体力，甚至坐上了红藤秘弈的牌桌。

**v0.8.0-beta.11 预发行版**　·　免费开源，不卖激活码，不收进群费。反馈 QQ 群 **809778002**。

**Beta 11** 旅馆新局可以指定侦探主控，满弹短按 E，满能量优先长按 E。修复行装整顿走到沙漏旁却没有按 F 的问题，减少普通历练领奖时的重复读图。

**今日计划可以直接输入挑战次数。** 普通副本每次 30 体力，旅馆启示每次 60 体力，双倍领取计 2 次。要连续刷多管体力，加入目标后勾选「自动使用体力药」，选择「按需」或填写最多用几瓶。默认不用药。

第一次用只需下载 [Windows x64 便携包](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.11/Maid49-v0.8.0-beta.11-Windows-x64.zip)，解压到新文件夹，打开 `49号女仆.exe`。无需安装 Python。更新前先停掉旧版任务，保留旧目录和已有记录。

[旅馆三种任务](使用说明.md#旅馆的三种任务)　·　[今日计划](使用说明.md#今日计划)　·　[后台模式](使用说明.md#后台模式)　·　[SHA-256 校验表](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.11/SHA256SUMS.txt)

**测试范围**　开发期间，海基主控已通关辉煌岁月 I 和 IV。窃语与秘辛 IV、摩登时代 IV 受游戏解锁条件限制，雾宁主控、从预览返回选人再换位、分身换位和连续补药仍待实测。四类普通历练均已分段实领，最新的入口和领奖修正已在狼王的狩猎三阶验证。首次使用建议在场观察。

> [!WARNING]
> 本项目由玩家制作，与游戏官方无隶属关系。[游戏服务协议](https://silverpalace.leyuansu.com/zh-cn/terms-of-service)对第三方工具的使用有限制，自动操作可能带来账号处罚风险。请自行阅读协议后决定是否使用。
>
> **需要接手时先停止。** 前台按 **F9**。后台先让分身窗口获得焦点再按 **F9**，也可以在助手里点停止。刚提交过领取、购买或交杯时，请先核对游戏里的结果。

## 第一次使用，先更新体力和行程

1. 从[项目发布页](https://github.com/HeyAndLu/Maid49/releases)选择 Windows x64 便携包，核对同版校验表，完整解压到新目录。保留旧版和原数据，退出旧版后再打开新版本。
2. 先选前台。手动登录游戏，使用简体中文和默认键位，把游戏客户区设为 **1920 × 1080**。回到城市后，打开 `49号女仆.exe`。
3. 在「安全与隐私」点「核对游戏版本」。建议先开启「保护精力和空闲行程」，再点「保存设置」。阿芙更新读数时可能需要在游戏里切换页面。只有允许她操作当前游戏窗口时，才关闭「只读模式」并保存。
4. 在「今日计划」顶部确认「识别 UID」已开启，核对当前登录角色。**主动更新也可能领取已生效月卡的当天奖励。** 只想更新读数时，先在「免费领取」取消勾选「月卡已生效时，领取当日奖励」，确认设置已保存。资源保护不会代替这项选择。
5. 点「更新体力」，等本次操作结束、核对账号和读数后，再点「更新行程」。窄窗口中两个按钮会显示为「体力」和「行程」。看到两项读数后就可以停在这里，无需开始今日计划。

「体力与周常」方便查看已有记录和预计恢复时间。想读取游戏里的最新数值，请回到「今日计划」使用上面两个按钮。

## 按目标选入口

| 想做的事 | 左侧入口 | 运行前先看 |
| --- | --- | --- |
| 收租、收邮件、安排副本 | 今日计划 | 核对免费领取、挑战次数、预计体力、用药选择和空闲行程 |
| 看恢复时间及本周进度 | 体力与周常 | 空闲时依据已保存的读数计时 |
| 刷材料、手法和行装 | 历练与战斗 | 先核对关卡、等阶和准备领取的份数 |
| 重复刷一个副本 | 连续刷本 | 用药设置是至少留几瓶，填 0 可能用完库存。今日计划填的是本次最多用几瓶 |
| 安排周本 | 重案回顾 | 先核对共享次数和领奖所需的体力 |
| 调整队伍与打法 | 搭档与手法 | 先核实当前搭档和战斗模式 |
| 做咖啡、打牌 | 咖啡工坊、红藤秘弈 | 核对空闲行程，红藤胜局是否领奖单独选择 |
| 补旅馆周分、刷启示或推关 | 希尔伯特旅馆 | 可指定侦探主控。免费周奖和花体力领启示分开设置，今日计划也能安排 |
| 跳剧情、自动战斗 | 小工具与设置 | 先核对游戏所在桌面，再开启需要的工具 |

想直达咖啡工坊，可以在助手未运行时用 `49号女仆.exe --module coffee` 打开。这个参数只选页面，不会替你开始任务。[查看 `--module` 用法](使用说明.md#从主桌面直达一个功能页)

## 在桌面分身里运行

后台模式仍在测试。先退出主桌面的游戏和托盘启动器，再以管理员身份打开完整便携包。进入「桌面分身」，按提示打开分身并亲自完成 Windows 验证。游戏需要在分身自己的前台，主桌面上的查看器可以置底。

- 看到「已接单」后可关助手主页。要继续运行，请保留查看器并选择「放到后台」。
- 想保留游戏，请看清「断开」和「退出并注销」的区别。**退出查看器可能注销分身并关闭其中的程序**，请先保存工作。
- 是否可用取决于 Windows 的子会话、服务和远程桌面控件。换电脑后请先核对[后台设置](使用说明.md#后台模式)。

## 识别与账号

「安全与隐私 → 全局识别范围」默认在参考位置的上、下、左、右各找 30 像素，可设 30 到 150。保存后重启助手和分身。此设置只改变查找范围，点击仍以实际控件为准。

开启 UID 识别时，先从当前画面读号，必要时去待办补读。关闭后使用独立的本机单号记录，无法识别换号。换角色或账号前请重新开启。遇到待核对的领取或消耗，请保留原记录，先查游戏结果。

## 更新与下载

- 看本版改了什么，点左下角「更新日志」查看[随包日志](notices/变更.md)。
- 查看已发布的新版，点「检查更新」，在「在线更新」页点「打开 GitHub 发布页」。它会打开[项目发布页](https://github.com/HeyAndLu/Maid49/releases)。
- 助手启动时会检查一次公开发行列表。下载和安装由你决定。选同一版本的 Windows x64 便携包与 `SHA256SUMS.txt` 核对，源码附件单独提供。

## 反馈和建议

遇到问题先查[已有反馈](https://github.com/HeyAndLu/Maid49/issues)，再选 [报告问题](https://github.com/HeyAndLu/Maid49/issues/new?template=bug.yml) 或 [提个建议](https://github.com/HeyAndLu/Maid49/issues/new?template=suggestion.yml)。写明版本、分辨率、当时的页面和预期结果就很有帮助。

排查记录保存在本机，导出前可以选择是否附图。公开反馈请遮住 UID、昵称、私人路径和聊天信息。请勿提交密码、验证码、完整账本、原始日志或未经检查的反馈包。

## 源码与构建

[本版标签](https://github.com/HeyAndLu/Maid49/tree/v0.8.0-beta.11)　·　[对应源码 ZIP](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.11/Maid49-v0.8.0-beta.11-Source.zip)　·　[校验清单](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.11/SHA256SUMS.txt)

正式入口为 `main.py` 和 `app.py`，功能代码在 `modules/`，界面在 `ui/`，桌面分身控制器在 `modules/background/native/`。旅馆的事件、启示识别索引和选择策略随源码提供。[索引来源与范围](notices/来源.md#旅馆资料与源码范围)说明了游戏资料和项目代码的区别。

从本版源码 ZIP 解压到一个新目录，在包含 `main.py` 的目录打开 PowerShell。构建命令只从正式入口收集依赖，仓库保留的旧版根目录脚本、`devtools/`、`engine/` 与旧版分身目录供对照，开发时请使用 `build_tools/` 内的构建器。

### 准备依赖和运行环境

正式便携构建使用 Windows x64 的 Python 3.14.7，依赖见 [requirements.txt](requirements.txt)。源码树不含模型权重或运行环境。请按[第三方组件说明](notices/第三方组件.md)核对 `assets/ocr/PP-OCRv6_rec_small.onnx`，摘要和来源见 [RapidOCR 模型声明](notices/MODEL_LICENSES.md)。

后台功能需要完整便携包和同版[原生分身控制器](modules/background/native/)。构建需要 .NET Framework 4.8、系统 x64 C# 编译器及符合依赖清单的独立基础解释器。

从本版发行页下载 [afu-1004.ico](https://github.com/HeyAndLu/Maid49/releases/download/v0.8.0-beta.11/afu-1004.ico)，放在源码根目录的 `assets/afu-1004.ico`。它与同版便携包 `程序/assets/afu-1004.ico` 完全一致。构建时会核对原件摘要。

将 `$modelFile` 设为核实过的 PP-OCRv6 small 文件绝对路径。已安装 Pillow 12.3.0 时将 `$pillowBundle` 设为 `$null`。如使用其他版本，可将它设为原版 Beta 7 公开 Windows x64 便携 ZIP 的绝对路径。构建器核对整个 ZIP 后只读取其中的 Pillow 12.3.0 及附带许可。

```powershell
$buildDir = (Get-Location).Path
$builder = Join-Path $buildDir 'build_tools\package_portable.py'
$materials = @('--ocr-weight', $modelFile)
if ($pillowBundle) { $materials += @('--pillow-bundle', $pillowBundle) }
python -IB -X utf8 $builder @materials
if ($LASTEXITCODE -ne 0) { throw '构建预查失败' }
python -IB -X utf8 $builder @materials --assemble --live-build
if ($LASTEXITCODE -ne 0) { throw '构建未完成，请保留现场' }
python -IB -X utf8 $builder @materials --verify
if ($LASTEXITCODE -ne 0) { throw '成品核对失败' }
```

预查、构建和复核使用同一组输入。结果写入新目录下的 `dist`，不要将它提交到源码仓库。若直接从源码运行，请在独立的源码目录中准备好匹配的依赖，并将模型放在该目录的 `assets/ocr/PP-OCRv6_rec_small.onnx`，再运行 `python -IB -X utf8 main.py`。

## 许可与致谢

项目代码按 [GNU GPL 第 3 版](LICENSE) 提供，不作适销性或特定用途保证。作者提供免费下载，不限制许可证授予的权利。游戏名称、第三方素材和模型归各自权利人所有。

[来源与修改说明](notices/来源.md)　·　[第三方组件](notices/第三方组件.md)　·　[运行库说明](notices/运行库说明.md)　·　[红藤秘弈实战手册源文件](红藤秘弈实战手册.html)

---

由 **老夫不善言辞** · [HeyAndLu](https://github.com/HeyAndLu) 维护。感谢每一位告诉阿芙哪里走错了的朋友。
