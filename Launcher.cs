using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("49号女仆")]
[assembly: AssemblyDescription("女仆协会四十九号女仆阿芙为您服务 · 免费测试版 · 无需激活码")]
[assembly: AssemblyCompany("老夫不善言辞 · HeyAndLu")]
[assembly: AssemblyCopyright("49号女仆 · 免费测试版 · github.com/HeyAndLu/Maid49")]
[assembly: AssemblyInformationalVersion("0.8.0-beta.6")]
[assembly: AssemblyProduct("49号女仆")]
[assembly: AssemblyVersion("0.8.0.6")]
[assembly: AssemblyFileVersion("0.8.0.6")]

// 仅以固定路径运行随包解释器。启动器不联网、不提权、不转发用户提供的游戏指令。
internal static class Launcher
{
    // 与 devtools/runtime_check.py 同步。此退出码表示已向玩家显示具体的组件修复说明。
    private const int RuntimeNoticeShown = 78;

    // 公开入口只接受空参数。成功启动后将助手退出码原样返回给系统。
    [STAThread]
    private static int Main(string[] args)
    {
        // 拒绝带参数的快捷方式，按命令行用法错误返回 2，避免触发任何隐藏任务。
        if (args.Length != 0) return 2;
        string root = AppDomain.CurrentDomain.BaseDirectory;
        try
        {
            string code = Path.Combine(root, "程序");
            string runtime = Path.Combine(root, "运行环境");
            string exe = Path.Combine(runtime, "pythonw.exe");

            ProcessStartInfo app = new ProcessStartInfo(exe);
            app.UseShellExecute = false;
            app.WorkingDirectory = code;
            app.CreateNoWindow = true;

            // 向助手传递启动器进程号。启动器意外退出时停止任务，保留独立的松键进程。
            using (Process parent = Process.GetCurrentProcess())
                app.EnvironmentVariables["MAID49_LAUNCHER_PID"] =
                    parent.Id.ToString(System.Globalization.CultureInfo.InvariantCulture);

            // 隔离外部解释器配置、禁止生成缓存，并固定 UTF-8 以兼容中文安装路径。
            app.Arguments = "-IB -X utf8 main.pyc";
            using (Process child = Process.Start(app))
            {
                if (child == null) throw new InvalidOperationException("无法启动随包运行环境。");
                child.WaitForExit();
                // 缺少运行库时保留助手给出的具体提示，不再叠加无关的解压错误。
                if (child.ExitCode != 0 && child.ExitCode != RuntimeNoticeShown)
                    MessageBox.Show("程序已退出，返回值 " + child.ExitCode +
                                    "。请检查是否完整解压，并查看使用说明。", "49号女仆",
                                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return child.ExitCode;
            }
        }
        catch (Exception)
        {
            MessageBox.Show("无法启动随包运行环境。请完整解压到新目录，再查看使用说明。", "49号女仆",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
