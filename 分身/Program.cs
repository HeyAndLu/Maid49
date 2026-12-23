using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("49号女仆 · 桌面分身")]
[assembly: System.Reflection.AssemblyDescription("Windows 10 / 11 本机独立桌面控制器")]

namespace LocalDesk
{
    /// <summary>控制器仅从工具页接收固定的启动方式、进程号和事件编号。</summary>
    internal static class Program
    {
        /// <summary>在 STA 线程托管原生 ActiveX，用用户隔离的全局互斥量限制整个框架只有一个控制器。</summary>
        [STAThread]
        public static int Main(string[] args)
        {
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try
            {
                bool login=args.Length==1 && args[0]=="--login";
                if ((!login && args.Length!=3) || !Sessions.Elevated())
                {
                    MessageBox.Show("请以管理员身份打开同一目录的 49号女仆.exe，再进入小工具中的桌面分身。","阿芙");
                    return 2;
                }
                if (Sessions.Here != Sessions.WTSGetActiveConsoleSessionId())
                {
                    MessageBox.Show("请在主桌面启动分身，不能在子桌面里再次展开。","阿芙");
                    return 3;
                }
                bool isNew;
                // 设置窗独立于远程桌面。密码不经过主界面、命令行、日志或分身任务通道。
                if (login)
                {
                    if (!Sessions.Interactive()) return 3;
                    // 保留旧版的单窗互斥量。再点设置仅请求原窗口显示，事件不含账户、文本或保存指令。
                    string wakeName=@"Local\Maid49.Login.Show.v1."+Sessions.User().Value;
                    using (var settings=new Mutex(false,@"Local\Maid49.Login.Options.v1",out isNew))
                    {
                        if (!isNew)
                        {
                            EventWaitHandle existing;
                            if (EventWaitHandle.TryOpenExisting(wakeName,out existing))
                            {
                                using (existing) existing.Set();
                                return 0;
                            }
                            // 旧版设置窗没有通知事件，不能改动或关闭它。给出确切名称供本人切回。
                            MessageBox.Show("设置已打开。请按 Alt + Tab 切到「阿芙 · 分身自动登录」。",
                                "自动登录",MessageBoxButtons.OK,MessageBoxIcon.Information);
                            return 4;
                        }
                        using (var wake=new EventWaitHandle(false,EventResetMode.AutoReset,wakeName))
                        using (var dialog=new LoginOptions(wake)) Application.Run(dialog);
                    }
                    return 0;
                }
                using (var gate = new Mutex(false, @"Global\LocalDesk.Viewer.v1." + Sessions.User().Value, out isNew))
                {
                    if (!isNew)
                    {
                        MessageBox.Show("控制器已经打开。请从任务栏或通知区域返回原窗口。","后台桌面");
                        return 4;
                    }
                    using (var owner = new Afu(args))
                    using (var window = new Viewer(owner))
                    {
                        // UI 异常也要立即撤销任务，不能让有异常的窗口继续为执行器发心跳。
                        Application.ThreadException += delegate(object source, ThreadExceptionEventArgs e)
                        {
                            window.EmergencyClose();
                            MessageBox.Show("控制器异常，已撤销接入。请确认子桌面的任务已停。错误 0x" +
                                e.Exception.HResult.ToString("X8"), "后台桌面");
                            Application.Exit();
                        };
                        // 只在查看器的界面线程过滤本窗口消息，覆盖工具栏和子会话控件，不占主桌面热键。
                        Application.AddMessageFilter(window);
                        try { Application.Run(window); }
                        finally { Application.RemoveMessageFilter(window); }
                    }
                }
                return 0;
            }
            catch (Exception ex)
            {
                MessageBox.Show("操作未完成，系统错误 0x" + ex.HResult.ToString("X8") + "。","后台桌面");
                return 5;
            }
        }

        /// <summary>只切换子会话功能。confirmedEnable 仅表示本人已经同意准备界面列明的开启操作，关闭必须另问。</summary>
        internal static int ChangeSwitch(bool enable, bool confirmedEnable=false)
        {
            if (!Sessions.Elevated()) return 6;
            var before = EnvironmentInfo.Read();
            if (before.Problem != null || before.PendingSwitch || before.PendingChild || before.Child != Sessions.None) return 7;
            if (before.Enabled == enable) return 0;
            string action = enable ? "开启" : "关闭";
            string effect = enable ? "此开关会保留到手动关闭。不会开放网络远程桌面，开启子会话不会保存密码。"
                : "这会影响本机所有依赖子会话的应用。请确认没有其他用户使用此功能。";
            if (!(enable && confirmedEnable) && MessageBox.Show("确定" + action + " Windows 本地子会话？\n\n" + effect,
                "更改本机设置",MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)
                != DialogResult.Yes) return 8;
            // 防止确认期间另一个应用建立分身；不尝试注销、强制断开或绕过系统限制。
            var now = EnvironmentInfo.Read();
            if (now.Problem != null || now.PendingSwitch || now.PendingChild ||
                now.Child != Sessions.None || now.Enabled != before.Enabled) return 7;
            if (!Sessions.WTSEnableChildSessions(enable))
            {
                int error = Marshal.GetLastWin32Error();
                MessageBox.Show("Windows 拒绝了此次更改，系统错误 " + error + "。","后台桌面");
                return 9;
            }
            bool final;
            return Sessions.WTSIsChildSessionsEnabled(out final) && final == enable ? 0 : 10;
        }
    }
}
