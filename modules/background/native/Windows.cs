using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.ServiceProcess;
using Microsoft.Win32;

namespace LocalDesk
{
    /// <summary>封装本机的 Windows 会话。编号来自系统，绝不以窗口名或上次登录的编号替代。</summary>
    internal static class Sessions
    {
        // WTS 的空编号是无符号 -1；0 是服务会话，不能交给交互程序。
        internal const uint None = 0xffffffff;
        internal static readonly uint Here = (uint)Process.GetCurrentProcess().SessionId;
        [DllImport("kernel32.dll")] internal static extern uint WTSGetActiveConsoleSessionId();
        [DllImport("kernel32.dll")] internal static extern long GetTickCount64();
        [DllImport("wtsapi32.dll", SetLastError = true)]
        internal static extern bool WTSIsChildSessionsEnabled(out bool enabled);
        [DllImport("wtsapi32.dll", SetLastError = true)]
        internal static extern bool WTSEnableChildSessions(bool enabled);
        [DllImport("wtsapi32.dll", SetLastError = true)]
        private static extern bool WTSGetChildSessionId(out uint child);
        [DllImport("wtsapi32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        private static extern bool WTSQuerySessionInformationW(IntPtr server, uint id, int field, out IntPtr data, out uint size);
        [DllImport("wtsapi32.dll")] private static extern void WTSFreeMemory(IntPtr p);
        [DllImport("user32.dll")] private static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
        [DllImport("user32.dll")] private static extern bool CloseDesktop(IntPtr desktop);
        [DllImport("user32.dll")] private static extern IntPtr GetThreadDesktop(uint threadId);
        [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
        [DllImport("user32.dll", CharSet=CharSet.Unicode)]
        private static extern bool GetUserObjectInformationW(IntPtr handle, int field, System.Text.StringBuilder text, int length, out int needed);

        /// <summary>判断本进程是否已获管理员权限，用于拆开设置助手和日常界面。</summary>
        internal static bool Elevated()
        {
            using (var me = WindowsIdentity.GetCurrent())
                return new WindowsPrincipal(me).IsInRole(WindowsBuiltInRole.Administrator);
        }

        /// <summary>读当前用户 SID，仅供内核对象隔离，不写日志。</summary>
        internal static SecurityIdentifier User()
        {
            using (var me = WindowsIdentity.GetCurrent()) return me.User;
        }

        /// <summary>查询本会话的子会话。返回 0 表示查询有效，child 为 None 表示从未连接或已注销。</summary>
        internal static int Child(out uint child)
        {
            uint id;
            bool ok = WTSGetChildSessionId(out id);
            int error = ok ? 0 : Marshal.GetLastWin32Error();
            child = None;
            // Win10 现场在冷启动时返回 ERROR_NOT_FOUND；不可把拒绝访问等错误也当作空闲。
            if (!ok) return error == 1168 ? 0 : (error == 0 ? 1 : error);
            if (id == None) return 0;
            if (id == 0 || id == Here || id > Int32.MaxValue) return 13; // ERROR_INVALID_DATA
            child = id;
            return 0;
        }

        /// <summary>取指定会话的 WTS_CONNECTSTATE_CLASS，0 活动，4 已断开，-1 查询失败。</summary>
        internal static int State(uint id)
        {
            IntPtr p;
            uint size;
            // WTSConnectState = 8，服务端句柄 0 只指向本机。
            if (id == None || !WTSQuerySessionInformationW(IntPtr.Zero, id, 8, out p, out size)) return -1;
            try { return size >= 4 && p != IntPtr.Zero ? Marshal.ReadInt32(p) : -1; }
            finally { WTSFreeMemory(p); }
        }

        /// <summary>在内存里临时取得 WTS 用户或域字段，查询失败返回 null。</summary>
        private static string IdentityPart(uint id, int field)
        {
            IntPtr p;
            uint size;
            if (!WTSQuerySessionInformationW(IntPtr.Zero, id, field, out p, out size)) return null;
            try { return p != IntPtr.Zero && size >= 2 ? Marshal.PtrToStringUni(p) : null; }
            finally { WTSFreeMemory(p); }
        }

        /// <summary>核对本机父子关系及当前用户，避免把同名窗口或其他登录当作自己的桌面。</summary>
        internal static bool Paired(uint child)
        {
            return Owned(child,0);
        }

        /// <summary>只有当前控制台用户自己已经断开的子桌面可自动接回，不能接管其他桌面。</summary>
        internal static bool CanResume(uint child)
        {
            return Owned(child,4);
        }

        /// <summary>会话号、桌面状态和 Windows 身份必须同时吻合。0 为已连接，4 为断开。</summary>
        private static bool Owned(uint child,int expectedState)
        {
            uint actual;
            if (Here == 0 || Here != WTSGetActiveConsoleSessionId() || child == None ||
                Child(out actual) != 0 || actual != child || State(child) != expectedState) return false;
            // WTSUserName=5、WTSDomainName=7。仅用于比对，不返回姓名给界面或客户端。
            string user = IdentityPart(Here, 5), domain = IdentityPart(Here, 7);
            return !String.IsNullOrEmpty(user) && domain != null &&
                String.Equals(user, IdentityPart(child, 5), StringComparison.OrdinalIgnoreCase) &&
                String.Equals(domain, IdentityPart(child, 7), StringComparison.OrdinalIgnoreCase);
        }

        [DllImport("kernel32.dll", SetLastError=true)]
        private static extern bool SetProcessShutdownParameters(uint level, uint flags);
        [DllImport("wtsapi32.dll", SetLastError=true)]
        private static extern bool WTSLogoffSession(IntPtr server, uint id, bool wait);
        [DllImport("wtsapi32.dll", SetLastError=true, ExactSpelling=true)]
        private static extern bool WTSEnumerateSessionsW(IntPtr server, uint reserved, uint version,
                                                         out IntPtr data, out uint count);

        /// <summary>只调整查看器自身的退出次序。0x380 属于先于普通应用收尾的进程范围。</summary>
        internal static bool PreferEarlyShutdown()
        {
            return SetProcessShutdownParameters(0x380,0);
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct SessionRow
        {
            internal uint Id;
            internal IntPtr Station;
            internal int State;
        }

        /// <summary>只持有当前连接核实过的子桌面。断开或退出时绝不按当时发现的编号重新绑定。</summary>
        internal sealed class BoundChild
        {
            private readonly uint id;
            private readonly long logon;
            private bool attempted;
            internal bool Submitted { get; private set; }

            private BoundChild(uint value,long stamp) { id=value; logon=stamp; }

            // 同手动注销使用的 x64 WTSINFOEX_LEVEL1_W 前缀。Level 补齐后起始于 8，
            // 12 字节状态字段、33+21+18 个宽字符，再按 8 字节对齐到 LogonTime。
            private static long LoginStamp(uint child,int state,bool requireUnlocked=false)
            {
                IntPtr data;
                uint size;
                if (IntPtr.Size!=8 || child==0 || child==Here || child>Int32.MaxValue ||
                    !WTSQuerySessionInformationW(IntPtr.Zero,child,25,out data,out size)) return 0;
                try
                {
                    if (data==IntPtr.Zero || size<176 || Marshal.ReadInt32(data)!=1 ||
                        Marshal.ReadInt32(data,8)!=(int)child || Marshal.ReadInt32(data,12)!=state) return 0;
                    // 首次绑定时复用这份 WTS 结果，等到子端同样能看到 UNLOCK。注销时允许已断开。
                    if (requireUnlocked && Marshal.ReadInt32(data,16)!=1) return 0;
                    return Marshal.ReadInt64(data,168);
                }
                finally { WTSFreeMemory(data); }
            }

            /// <summary>仅接在本轮已登录、已配对的连接之后。读不到登录时间不能退化成只认会话号。</summary>
            internal static BoundChild BindPaired(uint child)
            {
                long stamp=LoginStamp(child,0,true);
                return stamp>0 ? new BoundChild(child,stamp) : null;
            }

            /// <summary>仅复查本轮首次绑定的活动登录。子端迟到时不得把相同编号的新登录交给旧请求。</summary>
            internal bool MatchesUnlocked(uint child)
            {
                return child==id && LoginStamp(id,0,true)==logon;
            }

            /// <summary>原子桌面归属、状态及同次登录三项一致后单次异步提交。仅关机时允许仍在连接中。</summary>
            internal bool Submit(bool shutdown,Func<bool> cancelled,out int error)
            {
                error=0;
                if (attempted) return Submitted;
                int state=State(id);
                if ((state!=4 && !(shutdown && state==0)) || !Owned(id,state) ||
                    LoginStamp(id,state)!=logon) return false;
                uint current;
                if (Child(out current)!=0 || current!=id || Here!=WTSGetActiveConsoleSessionId()) return false;
                // 会话查询可能耗时，紧邻唯一提交点再查一次本次查看器的停止回执。
                if (cancelled()) return false;
                attempted=true;
                Submitted=WTSLogoffSession(IntPtr.Zero,id,false);
                if (!Submitted)
                {
                    error=Marshal.GetLastWin32Error();
                    if (error==0) error=1;
                }
                return Submitted;
            }

            /// <summary>父会话仍活动、父子关系解除且系统枚举中原编号不存在才记作已注销。</summary>
            internal bool Gone()
            {
                uint current,count;
                IntPtr data;
                if (Here!=WTSGetActiveConsoleSessionId() || Child(out current)!=0 || current!=None ||
                    !WTSEnumerateSessionsW(IntPtr.Zero,0,1,out data,out count)) return false;
                try
                {
                    int step=Marshal.SizeOf(typeof(SessionRow));
                    if (data==IntPtr.Zero || count==0 || count>Int32.MaxValue/step) return false;
                    bool here=false;
                    for (int i=0;i<count;++i)
                    {
                        IntPtr row=IntPtr.Add(data,i*step);
                        var item=(SessionRow)Marshal.PtrToStructure(row,typeof(SessionRow));
                        if (item.Id==id) return false;
                        if (item.Id==Here && item.State==0) here=true;
                    }
                    return here;
                }
                finally { WTSFreeMemory(data); }
            }
        }

        /// <summary>部分控件不通知登录完成。只在会话已配对时，按真实会话号确认资源管理器已启动。</summary>
        internal static bool HasShell(uint session)
        {
            bool found = false;
            foreach (var proc in Process.GetProcessesByName("explorer"))
            {
                using (proc)
                {
                    try { if ((uint)proc.SessionId == session && !proc.HasExited) found = true; }
                    catch (InvalidOperationException) { /* 枚举后进程已经退出。 */ }
                    catch (System.ComponentModel.Win32Exception) { /* 权限不足不作已就绪证据。 */ }
                }
            }
            return found;
        }

        /// <summary>取桌面对象名，仅读取 UOI_NAME=2，不切换桌面。</summary>
        private static string DesktopName(IntPtr desktop)
        {
            var name = new System.Text.StringBuilder(256);
            int length;
            return desktop != IntPtr.Zero && GetUserObjectInformationW(desktop, 2, name, name.Capacity * 2, out length)
                ? name.ToString() : null;
        }

        /// <summary>读取调用方真实锁屏标志及输入桌面。安全桌面、切用户或读取失败时撤销任务。</summary>
        internal static bool Interactive()
        {
            IntPtr p;
            uint n;
            // WTS_INFO_CLASS 的 WTSSessionInfoEx=25；x64 的 Level 后补齐 4 字节。
            if (Here == 0 || IntPtr.Size != 8 || !WTSQuerySessionInformationW(IntPtr.Zero, Here, 25, out p, out n))
                return false;
            try
            {
                // WTSINFOEX_LEVEL1_W 前三个成员依次为会话号、WTSActive=0、UNLOCK=1。
                if (p == IntPtr.Zero || n < 20 || Marshal.ReadInt32(p) != 1 ||
                    Marshal.ReadInt32(p, 8) != (int)Here || Marshal.ReadInt32(p, 12) != 0 ||
                    Marshal.ReadInt32(p, 16) != 1) return false;
            }
            finally { WTSFreeMemory(p); }
            return ConsoleInput();
        }

        /// <summary>启动服务之前独立核实本机控制台及可见输入桌面。连接和实际操作仍使用上面的完整 WTS 检查。</summary>
        internal static bool ConsoleInput()
        {
            if (Here==0 || Here!=WTSGetActiveConsoleSessionId()) return false;
            IntPtr input = OpenInputDesktop(0, false, 1); // DESKTOP_READOBJECTS
            if (input == IntPtr.Zero) return false;
            try
            {
                string current = DesktopName(input);
                return !String.IsNullOrEmpty(current) && current == DesktopName(GetThreadDesktop(GetCurrentThreadId()));
            }
            finally { CloseDesktop(input); }
        }
    }

    /// <summary>只管理连接前已获确认的本机系统组件。没有改启动类型、策略、登录权限或网络端口的入口。</summary>
    internal static class LocalService
    {
        private const string Key=@"HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\TermService";

        /// <summary>查询真实运行状态。手动启动并不等于服务已经在工作。</summary>
        internal static ServiceControllerStatus State()
        {
            using (var service=new ServiceController("TermService",".")) return service.Status;
        }

        /// <summary>仅为禁止网络远程登录、服务指向系统原件的标准配置提供按需启动。未知策略保留现场。</summary>
        internal static bool SafeToStart()
        {
            const string terminal=@"HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Terminal Server";
            const string policy=@"HKEY_LOCAL_MACHINE\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services";
            object current=Registry.GetValue(terminal,"fDenyTSConnections",null);
            object managed=Registry.GetValue(policy,"fDenyTSConnections",null);
            if (!Object.Equals(current,1) || (managed!=null && !Object.Equals(managed,1))) return false;
            string host=Path.Combine(Environment.SystemDirectory,"svchost.exe");
            string dll=Path.Combine(Environment.SystemDirectory,"termsrv.dll");
            string registered=Convert.ToString(Registry.GetValue(Key,"ImagePath",""),CultureInfo.InvariantCulture);
            string library=Convert.ToString(Registry.GetValue(Key+@"\Parameters","ServiceDll",""),CultureInfo.InvariantCulture);
            string mode=Convert.ToString(Registry.GetValue(Key,"Start",""),CultureInfo.InvariantCulture);
            if ((mode!="2" && mode!="3") || !File.Exists(host) || !File.Exists(dll) ||
                !String.Equals(dll,Environment.ExpandEnvironmentVariables(library).Trim('"'),StringComparison.OrdinalIgnoreCase))
                return false;
            string image=Environment.ExpandEnvironmentVariables(registered).Trim();
            foreach (string executable in new string[] {host,"\""+host+"\""})
                foreach (string suffix in new string[] {" -k NetworkService"," -k NetworkService -p"})
                    if (String.Equals(image,executable+suffix,StringComparison.OrdinalIgnoreCase)) return true;
            return false;
        }

        /// <summary>后台等候至多 12 秒。只在确认过停止状态时请求启动一次，不重复启动、不停止共用服务。</summary>
        internal static bool Ready(bool allowStart, Func<bool> cancelled)
        {
            using (var service=new ServiceController("TermService","."))
            {
                long deadline=Sessions.GetTickCount64()+12000;
                if (service.Status==ServiceControllerStatus.Stopped)
                {
                    if (!allowStart || !Sessions.Elevated() || !SafeToStart() || !Sessions.ConsoleInput() || cancelled())
                        return false;
                    try { service.Start(); }
                    catch (InvalidOperationException)
                    {
                        // 同时被 Windows 按需启动时只读状态，不再补发一次。
                        service.Refresh();
                        if (service.Status!=ServiceControllerStatus.Running &&
                            service.Status!=ServiceControllerStatus.StartPending) throw;
                    }
                }
                while (!cancelled() && Sessions.GetTickCount64()<deadline)
                {
                    service.Refresh();
                    if (service.Status==ServiceControllerStatus.Running) return true;
                    if (service.Status!=ServiceControllerStatus.StartPending) return false;
                    System.Threading.Thread.Sleep(80); // 不占用界面消息循环，等待时仍能通过主端取消。
                }
                return false;
            }
        }
    }

    /// <summary>只读兼容性快照。按真实构建号区分 Win10/11，两者都可能报告 NT 10.0。</summary>
    internal sealed class EnvironmentInfo
    {
        // 客户端 10、9、8 的非脚本型 COM 类，均支持 IMsRdpClient8，按优先级检查实际注册。
        private static readonly string[] Classes = {
            "A0C63C30-F08D-4AB4-907C-34905D770C7D",
            "8B918B82-7985-4C24-89DF-C33AD2BBFBCD",
            "A3BC03A0-041D-42E3-AD22-882B7865C9C5"
        };
        internal string Os, Component, Clsid, Service, Problem, Edition;
        internal bool Enabled, IsConsole, Admin, IsHome, PendingSwitch, PendingChild;
        internal ServiceControllerStatus Status;
        internal uint Child = Sessions.None;
        internal int ChildState = -1;

        /// <summary>读取本机指定的注册表字段，保留缺项，避免猜测系统状态。</summary>
        private static string Setting(string path, string name)
        {
            return Convert.ToString(Registry.GetValue(path, name, ""), CultureInfo.InvariantCulture);
        }

        /// <summary>核对 x64 系统 ActiveX 服务路径，拒绝加载用户目录重定向的同名控件。</summary>
        internal static bool SystemControl(string guid)
        {
            string raw = Setting(@"HKEY_CLASSES_ROOT\CLSID\{" + guid + @"}\InprocServer32", "");
            string system = Path.Combine(Environment.SystemDirectory, "mstscax.dll");
            return !String.IsNullOrWhiteSpace(raw) && File.Exists(system) &&
                String.Equals(Path.GetFullPath(Environment.ExpandEnvironmentVariables(raw.Trim('"'))),
                              system, StringComparison.OrdinalIgnoreCase);
        }

        /// <summary>读取本机系统、组件、服务和子会话信息；不创建 ActiveX、不启动连接或服务。</summary>
        internal static EnvironmentInfo Read()
        {
            var e = new EnvironmentInfo();
            try
            {
                const string nt = @"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion";
                int build;
                Int32.TryParse(Setting(nt, "CurrentBuildNumber"), out build);
                e.Edition = Setting(nt, "EditionID");
                e.IsHome = e.Edition.StartsWith("Core", StringComparison.OrdinalIgnoreCase);
                e.Os = "Windows " + (build >= 22000 ? "11" : "10") + "  " + e.Edition + "  " +
                    Setting(nt, "DisplayVersion") + "   ·   " + build;
                e.IsConsole = Sessions.Here != 0 && Sessions.Here == Sessions.WTSGetActiveConsoleSessionId();
                e.Admin = Sessions.Elevated();
                int release;
                Int32.TryParse(Setting(@"HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full","Release"), out release);
                if (build < 10240 || Setting(nt,"InstallationType") != "Client" || IntPtr.Size != 8)
                    e.Problem = "需要 Windows 10 或 11 的 64 位客户端。";
                else if (release < 528040) e.Problem = "需要 .NET Framework 4.8 或更高版本。";
                for (int i=0; i<Classes.Length; i++)
                    if (SystemControl(Classes[i]))
                    {
                        e.Clsid = Classes[i];
                        e.Component = "RDP ActiveX " + (10-i) + "   ·   " +
                            FileVersionInfo.GetVersionInfo(Path.Combine(Environment.SystemDirectory,"mstscax.dll")).FileVersion.Split(' ')[0];
                        break;
                    }
                if (e.Clsid == null) e.Problem = "未找到可用的系统远程桌面控件。";
                string mode = Setting(@"HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Services\TermService","Start");
                e.Service = mode == "4" ? "已禁用" : mode == "3" ? "手动" : mode == "2" ? "自动" : "未知";
                if (mode == "4" || String.IsNullOrEmpty(mode)) e.Problem = "远程桌面服务不可用，请核对系统组件和策略。";
                e.Status=LocalService.State();
                e.Service+=e.Status==ServiceControllerStatus.Running ? " · 运行中" :
                    e.Status==ServiceControllerStatus.Stopped ? " · 已停止" : " · 正在变化";
                bool cold=e.Status==ServiceControllerStatus.Stopped || e.Status==ServiceControllerStatus.StartPending;
                if (!Sessions.WTSIsChildSessionsEnabled(out e.Enabled))
                {
                    int code=Marshal.GetLastWin32Error();
                    // 1062 服务未启动、1722 本地 RPC 尚未就绪，只准在服务运行后重新查询，拒绝访问绝不降级。
                    e.PendingSwitch=cold && (code==1062 || code==1722);
                    if (!e.PendingSwitch) e.Problem="无法读取子会话开关，系统错误 "+code+"。";
                }
                int error = Sessions.Child(out e.Child);
                e.PendingChild=cold && (error==1062 || error==1722);
                if (error!=0 && !e.PendingChild) e.Problem="无法确认子会话，系统错误 "+error+"。";
                if (e.Child != Sessions.None) e.ChildState = Sessions.State(e.Child);
                if (!e.IsConsole) e.Problem = "请从本机主桌面打开控制器，不支持嵌套分身。";
            }
            catch (Exception ex) { e.Problem = "系统检查未完成，错误 0x" + ex.HResult.ToString("X8") + "。"; }
            return e;
        }

        /// <summary>返回当前适合用户阅读的操作提示，区分已连接、可重连和全新桌面。</summary>
        internal string Hint
        {
            get
            {
                if (Problem != null) return Problem;
                if (Child != Sessions.None && ChildState != 4) return "已有活动或状态不明的子会话，本程序不会接管。";
                if (Status==ServiceControllerStatus.Stopped) return "本机远程桌面服务尚未运行，连接前将单独说明。";
                if (!Enabled) return "首次使用需开启本地子会话。系统开关会保留，可在此关闭。";
                if (Child != Sessions.None) return "已有断开的子会话。重连前请确认它属于你要恢复的工作。";
                return "就绪。连接后可在独立桌面里打开自己的程序。";
            }
        }

        /// <summary>控制台的脱敏报告，区分查到能力和真实连接通过。</summary>
        internal string Report()
        {
            return Os + Environment.NewLine + (Component ?? "无可用控件") + Environment.NewLine +
                "TermService 启动方式 " + Service + "，本机控制台 " + (IsConsole ? "是" : "否") +
                "，子会话开关 " + (Enabled ? "开" : "关") + Environment.NewLine +
                "子会话 " + (Child == Sessions.None ? "未检测到" : Child + "，连接状态 " + ChildState) +
                Environment.NewLine + Hint + (IsHome ? Environment.NewLine + "家庭版不在推荐支持范围。" : "");
        }
    }
}
