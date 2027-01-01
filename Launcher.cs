using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("49号女仆")]
[assembly: AssemblyDescription("女仆协会四十九号女仆阿芙为您服务 · 免费测试版 · 无需激活码")]
[assembly: AssemblyCompany("老夫不善言辞 · HeyAndLu")]
[assembly: AssemblyCopyright("49号女仆 · 免费测试版 · github.com/HeyAndLu/Maid49")]
[assembly: AssemblyInformationalVersion("0.8.0-beta.13")]
[assembly: AssemblyProduct("49号女仆")]
[assembly: AssemblyVersion("0.8.0.13")]
[assembly: AssemblyFileVersion("0.8.0.13")]

// 仅以固定路径运行随包解释器。启动器不联网、不提权、不转发用户提供的游戏指令。
internal static class Launcher
{
    // 与 modules/management/orchestration/runtime_check.py 同步。此退出码表示已向玩家显示具体的组件修复说明。
    private const int RuntimeNoticeShown = 78;
    // 分身失败已由手动入口或原查看器提示。保留非零状态，不再重复显示解压错误。
    private const int DesktopNoticeShown = 79;

    // 普通入口仍使用空参数。可选的固定快捷操作只管理本机分身，不能指定任务、坐标、文件或账号。
    [STAThread]
    private static int Main(string[] args)
    {
        // 只将下列固定的页面名转给 Python。分身快捷操作与页面直达互斥。
        string[] pages={"daily_plan", "daily_rewards", "energy", "dungeon", "repeat", "weekly", "combat", "coffee", "vine", "hotel", "tools", "launcher", "background"};
        string page="",delivery="";
        Guid request;
        // 自动投递只允许本轮 32 位编号。编号选定通道，不授予任务、切窗或输入权限。
        if (args.Length==2 && args[0]=="--desk-delivery" && Guid.TryParseExact(args[1],"N",out request) &&
            request!=Guid.Empty && args[1]==request.ToString("N"))
            delivery=args[1];
        else if (args.Length==2 && args[0]=="--module" && Array.IndexOf(pages,args[1])>=0)
            page=args[1];
        else if (args.Length>1 || (args.Length==1 && args[0]=="--module")) return 2;
        string action=args.Length==1 ? args[0] : "";
        if (action!="" && action!="--background" && action!="--resume-background" &&
            action!="--view-background" && action!="--park-background" &&
            action!="--stop-background" && action!="--exit-background" &&
            action!="--check-background" && action!="--resume-inspect" &&
            action!="--inspect-background" && action!="--close-background" &&
            action!="--login-background") return 2;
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
            // 始终覆盖进程环境中的同名项。手动打开、切换页面和本次投递均不能继承旧请求。
            app.EnvironmentVariables["MAID49_DESK_ACTION"]=action;
            app.EnvironmentVariables["MAID49_DESK_DELIVERY"]=delivery;

            // 向助手传递启动器进程号。启动器意外退出时停止任务，保留独立的松键进程。
            using (Process parent = Process.GetCurrentProcess())
                app.EnvironmentVariables["MAID49_LAUNCHER_PID"] =
                    parent.Id.ToString(System.Globalization.CultureInfo.InvariantCulture);

            // 隔离外部解释器配置、禁止生成缓存，并固定 UTF-8 以兼容中文安装路径。
            app.Arguments = "-IB -X utf8 main.pyc";
            if (page!="") app.Arguments += " --module "+page;
            using (Process child = Process.Start(app))
            {
                if (child == null) throw new InvalidOperationException("无法启动随包运行环境。");
                child.WaitForExit();
                // 缺少运行库时保留助手给出的具体提示，不再叠加无关的解压错误。
                if (delivery.Length == 0 && child.ExitCode != 0 && child.ExitCode != RuntimeNoticeShown &&
                    child.ExitCode != DesktopNoticeShown)
                    MessageBox.Show("程序已退出，返回值 " + child.ExitCode +
                                    "。请检查是否完整解压，并查看使用说明。", "49号女仆",
                                    MessageBoxButtons.OK, MessageBoxIcon.Warning);
                return child.ExitCode;
            }
        }
        catch (Exception)
        {
            // 自动投递失败时由主端按未握手处理。子桌面不能用弹窗占住迟到的启动器。
            if (delivery.Length != 0) return DesktopNoticeShown;
            MessageBox.Show("无法启动随包运行环境。请完整解压到新目录，再查看使用说明。", "49号女仆",
                            MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
