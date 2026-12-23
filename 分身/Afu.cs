using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Threading;

namespace LocalDesk
{
    /// <summary>查看器持有分身连接。主页可凭同一便携包身份重新取得按钮，不能跨会话接管。</summary>
    internal sealed class Afu : IDisposable
    {
        // 事件编号与 desk_link 同步。14 是已成功置底，15 是一份待读回执，16 区分是否发过许可。
        // 17 是尚未建立会话的空闲入口。从 18 起每种停止原因独占一个手动复位事件。
        internal const int Show = 0, Back = 1, Stop = 2, Exit = 3, Linked = 4, Online = 5,
                           Busy = 6, Game = 7, Attention = 8, Unsafe = 9, Frame = 10,
                           Attach = 11, Joining = 12, Available = 13,
                           Parked = 14, Report = 15, Issued = 16, Reconnect = 17, ReasonBase = 18;
        private const int ReasonCount = 18;
        // 新增的自动复位按钮只撤销请求。其后是只读的 Windows 登录等待状态。
        internal const int Abort = ReasonBase+ReasonCount, LoginPending = Abort+1;
        // 每单一次的置底请求与本轮连续置底证明。失效后手动再次置底不能补回证明。
        internal const int PrepareBack = LoginPending+1, ParkRun = PrepareBack+1;
        // 查看器只能向主界面申请一次确认，事件没有目标编号或批准权限。
        internal const int AskLogoff = ParkRun+1;
        // 仅确认后才请求专门的断开。普通关窗、F9 或断线都不产生这份释放证明。
        internal const int LeaveForLogoff = AskLogoff+1, LeftForLogoff = LeaveForLogoff+1;
        // 查看器与主界面状态交错时立即拒绝，主端继续已有的消息轮询。
        internal const int LeaveDenied = LeftForLogoff+1;
        // 主端发出到收尾期间始终保持，覆盖分身在两项任务之间短暂归还执行编号的空隙。
        internal const int HostRunning=LeaveDenied+1;
        // 从后台切回前台的请求及拒绝回执独立于关窗、主动停止和本人确认注销。
        internal const int SwitchFront=HostRunning+1, SwitchDenied=SwitchFront+1;
        private readonly EventWaitHandle[] events = new EventWaitHandle[SwitchDenied+1];
        private readonly object ownerSync=new object();
        private Process owner;
        private readonly string prefix;
        private readonly byte[] identity;
        private readonly NamedPipeServerStream homes;
        private volatile bool disposed;
        // 分身直接双击入口时，既有接回管道只承接一次短时的手动接入申请。不能代领主页按钮。
        private uint directPid, directSession;
        private long directUntil;

        /// <summary>每轮查看器刷新最多消费一份申请。过期、换桌面或停止时直接丢弃。</summary>
        internal uint TakeDirect(uint child)
        {
            lock (ownerSync)
            {
                uint pid=directPid;
                directPid=0;
                return !disposed && child==directSession && Sessions.GetTickCount64()<=directUntil ? pid : 0;
            }
        }

        /// <summary>零表示暂时没有主页。它只限定谁能提交下一单，不影响分身已经收到的任务。</summary>
        internal int MainPid
        {
            get
            {
                lock (ownerSync) return disposed || owner.HasExited ? 0 : owner.Id;
            }
        }
        /// <summary>取已验证的本轮主界面窗口。进程退出或窗口不可用时返回空，不寻找其他程序。</summary>
        internal IntPtr MainWindow()
        {
            try
            {
                lock (ownerSync)
                {
                    if (disposed || owner.HasExited) return IntPtr.Zero;
                    owner.Refresh();
                    return owner.MainWindowHandle;
                }
            }
            catch (InvalidOperationException) { return IntPtr.Zero; }
            catch (System.ComponentModel.Win32Exception) { return IntPtr.Zero; }
        }
        // 只允许从明确的「接回并启动」入口复用这一号已断开的子会话，且只能使用一次。
        private uint resumeId = Sessions.None;
        internal readonly bool StartGame;
        internal readonly bool StartAssistant;
        internal static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
        internal static readonly string Python = Path.Combine(Root, "运行环境", "pythonw.exe");
        internal static readonly string Launcher = Path.Combine(Root, "49号女仆.exe");

        [DllImport("advapi32.dll", SetLastError=true)]
        private static extern bool OpenProcessToken(IntPtr process, uint rights, out IntPtr token);
        [DllImport("advapi32.dll", SetLastError=true)]
        private static extern bool GetTokenInformation(IntPtr token, int field, out int flag, int size, out int used);
        [DllImport("kernel32.dll")] private static extern bool CloseHandle(IntPtr handle);

        /// <summary>核实进程仍是本用户、管理员令牌、目标会话和同一包内的解释器。只查询身份，不修改令牌。</summary>
        internal static bool IsPython(Process process, uint session)
        {
            IntPtr token;
            if (process.HasExited || process.SessionId != session ||
                !String.Equals(process.MainModule.FileName, Python, StringComparison.OrdinalIgnoreCase) ||
                !OpenProcessToken(process.Handle, 8, out token)) return false; // TOKEN_QUERY
            try
            {
                int elevated, used;
                using (var identity = new WindowsIdentity(token))
                    return Sessions.User().Equals(identity.User) &&
                        GetTokenInformation(token, 20, out elevated, 4, out used) && used == 4 && elevated != 0; // TokenElevation
            }
            finally { CloseHandle(token); }
        }

        /// <summary>绑定发起此次打开动作的界面进程和随机编号，不接受脱离工具页的启动请求。</summary>
        internal Afu(string[] args)
        {
            int pid;
            Guid id;
            if (!Sessions.Elevated() || args.Length != 3 ||
                (args[0] != "--maid" && args[0] != "--view" && args[0] != "--assistant" && !ResumeArgument(args[0])) ||
                !Int32.TryParse(args[1], out pid) || pid <= 0 || !Guid.TryParseExact(args[2], "N", out id))
                throw new InvalidOperationException("请在管理员权限的阿芙工具页中启动。");
            owner = Process.GetProcessById(pid);
            try
            {
                if (!IsPython(owner, Sessions.Here)) throw new InvalidOperationException("启动来源不匹配。");
                StartAssistant = args[0] == "--assistant";
                StartGame = args[0] != "--view" && !StartAssistant;
                prefix = @"Local\Maid49.Desk." + id.ToString("N") + ".";
                for (int i=0; i<events.Length; ++i)
                    events[i] = EventWaitHandle.OpenExisting(prefix+i);
                // 唯一查看器保留随机事件名，不写入磁盘。管道名只用于定位，不能代替双方身份检查。
                identity=System.Text.Encoding.ASCII.GetBytes(id.ToString("N"));
                homes=Channel.Create("Maid49.Rejoin.v1."+Sessions.User().Value+"."+Sessions.Here);
                var listener=new Thread(AcceptHomes);
                listener.IsBackground=true;
                listener.Name="Maid49.Rejoin";
                listener.Start();
            }
            catch { Dispose(); throw; }
        }

        /// <summary>在独立线程接受同一包重新打开的主页。错误或断线只丢弃本次请求，不操作分身。</summary>
        private void AcceptHomes()
        {
            while (!disposed)
            {
                try
                {
                    homes.WaitForConnection();
                    if (!disposed) BindHome();
                }
                catch (Exception)
                {
                    // 对方可能在任一阶段退出。一次异常不能中断现有执行端，也不能反复抢占处理器。
                    if (!disposed) Thread.Sleep(120);
                }
                finally
                {
                    try { if (!disposed) homes.Disconnect(); }
                    catch (IOException) { }
                    catch (InvalidOperationException) { }
                }
            }
        }

        /// <summary>等待对方的一个固定握手字节，最多两秒。超时断开，绝不把输入解释成任务命令。</summary>
        private bool Response(int expected)
        {
            var answer=Channel.Reply(homes);
            return answer.Wait(2000) && answer.Result==expected;
        }

        /// <summary>内核进程、会话、账户、路径和提升状态都匹配才交付本轮事件编号。旧主页仍在时禁止替换。</summary>
        private void BindHome()
        {
            uint session, pid;
            if (!Channel.GetNamedPipeClientSessionId(homes.SafePipeHandle, out session) ||
                !Channel.GetNamedPipeClientProcessId(homes.SafePipeHandle, out pid) ||
                pid==0 || pid>Int32.MaxValue) return;
            if (session!=Sessions.Here)
            {
                // 0x65 只来自已在该子桌面启动的同包管理员入口。它自己完成后续握手，
                // 不启动程序、不接收游戏参数，不读取主页随机编号，也不变更当前主页归属。
                if (!Sessions.Paired(session) || !Sessions.Interactive() || !Response(0x65)) return;
                using (var client=Process.GetProcessById((int)pid))
                {
                    if (!IsPython(client,session) || !Sessions.Paired(session)) return;
                    lock (ownerSync)
                    {
                        if (disposed || directPid!=0 || client.HasExited) return;
                        directPid=pid;
                        directSession=session;
                        directUntil=Sessions.GetTickCount64()+1500; // 最多十轮正常界面刷新。
                    }
                    homes.WriteByte(0x66);
                    Response(0x67);
                }
                return;
            }
            if (!Response(0x61)) return;
            Process next=Process.GetProcessById((int)pid);
            try
            {
                if (!IsPython(next,session) || !Sessions.Interactive()) return;
                lock (ownerSync) if (disposed || (!owner.HasExited && owner.Id!=next.Id)) return;
                homes.Write(identity,0,identity.Length);
                // 0x62 表示新主页已成功打开全部原有事件。旧的在途位不属于它，执行状态由子端另报。
                if (!Response(0x62) || next.HasExited) return;
                lock (ownerSync)
                {
                    if (disposed || (!owner.HasExited && owner.Id!=next.Id)) return;
                    Mark(HostRunning,false);
                    owner.Dispose();
                    owner=next;
                    next=null;
                }
                // 最后一个应答只为确认对方已读完，避免 Disconnect 丢弃尚未读取的字节。
                homes.WriteByte(0x63);
                Response(0x64);
            }
            finally { if (next!=null) next.Dispose(); }
        }

        /// <summary>只接收刚由主端读取的明确会话号，不接受计算机名、路径或用户提供的命令。</summary>
        private bool ResumeArgument(string arg)
        {
            const string key="--resume=";
            uint actual;
            return arg.StartsWith(key,StringComparison.Ordinal) &&
                UInt32.TryParse(arg.Substring(key.Length),System.Globalization.NumberStyles.None,
                    System.Globalization.CultureInfo.InvariantCulture,out resumeId) &&
                resumeId!=Sessions.None && resumeId!=0 && Sessions.Child(out actual)==0 &&
                actual==resumeId && Sessions.State(actual)==4;
        }

        /// <summary>只在本次连接同一已断开桌面时使用显式复用选择，失败或再次连接都不重放。</summary>
        internal bool TakeResume(uint id)
        {
            uint selected=resumeId;
            resumeId=Sessions.None;
            return selected!=Sessions.None && id==selected && Sessions.CanResume(id);
        }

        /// <summary>仅在本轮握手存活期间为已验证的子进程保留一个只读证明，主端按真实管道服务端 PID 回查。</summary>
        internal EventWaitHandle Witness(uint pid)
        {
            bool created;
            var proof=new EventWaitHandle(true,EventResetMode.ManualReset,
                prefix+"worker."+pid.ToString(System.Globalization.CultureInfo.InvariantCulture),out created);
            if (!created) { proof.Dispose(); throw new InvalidOperationException("分身身份记录冲突"); }
            return proof;
        }

        /// <summary>仅判断是否有可联络的主界面，不决定查看器或执行端的存活。</summary>
        internal bool Alive { get { return MainPid!=0; } }
        /// <summary>读取按钮或状态。自动复位的按钮只消费一次，手动复位的任务状态可重复读取。</summary>
        internal bool Take(int index) { return events[index].WaitOne(0); }
        /// <summary>按实际状态设置手动复位事件。工具页可以随时重读，无需日志轮询。</summary>
        internal void Mark(int index, bool value)
        {
            if (value) events[index].Set();
            else events[index].Reset();
        }

        /// <summary>把第一次停机原因映射到主界面固定文案。异常原文、身份和进程路径都不作为消息发送。</summary>
        private static int Category(string reason)
        {
            switch (reason)
            {
                case "分身窗口 F9": case "子桌面 F9": return 0;
                // 分开记录子端后台等待和实际输入前超时，普通点击和缩小均不产生停止回执。
                case "子端等待心跳超时": return 1;
                case "输入前未等到新心跳": return 3;
                case "主界面请求停止": return 2;
                case "子桌面锁定或切换": case "桌面状态改变": return 4;
                case "分身画面不可用": case "执行段确认中断": return 5;
                case "查看器连续复核超时": return 6;
                case "分身心跳顺序或内容异常": case "分身心跳积压超限": return 7;
                case "任务通道中断": return 7;
                case "分身界面停止": return 8;
                case "子端看护终止": return 9;
                case "系统投递长时间未响应": case "本轮接入已超时": return 10;
                case "接入握手不完整": case "来源或父子关系不符": case "子端权限或程序位置不符": return 11;
                case "连接未完成": case "主端撤销请求": return 12;
                case "子端断开": case "子端通信中断": return 13;
                case "查看连接结束": case "请求断开": case "查看器即将退出": return 14;
                case "子端已结束": return 15;
                case "子桌面未连接": return 16;
                default: return 17;
            }
        }

        /// <summary>先更新内容，最后置位通知。未读回执不会因查看器下一次刷新被清除。</summary>
        internal void Record(string reason, bool issued, bool unsafeState)
        {
            if (events[Report].WaitOne(0)) return;
            int category=Category(reason);
            // 定时器的常规发布可能刚刚结束，先撤回旧在线位，再提交收尾，避免主端立即重连。
            Mark(Online,false);
            Mark(Joining,false);
            Mark(Available,false);
            Mark(Unsafe,unsafeState);
            Mark(Issued,issued);
            for (int i=0; i<ReasonCount; ++i) Mark(ReasonBase+i,i==category);
            Mark(Report,true);
        }

        /// <summary>关闭本端进程及事件句柄，保留用户自己的应用和文件。</summary>
        public void Dispose()
        {
            lock (ownerSync)
            {
                if (disposed) return;
                disposed=true;
                if (owner!=null) owner.Dispose();
            }
            if (homes!=null) homes.Dispose();
            foreach (var item in events) if (item!=null) item.Dispose();
        }
    }

    /// <summary>在用户本次点击后向已经核实的交互子会话投递固定启动器。没有触发器、密码或常驻服务。</summary>
    internal static class Delivery
    {
        /// <summary>只锁定本包的本地固定文件。拒绝网络、目录跳转、替换与运行期间写入。</summary>
        private static FileStream Pin(string file, string expected)
        {
            string root = Path.GetPathRoot(file);
            if (root.Length!=3 || new DriveInfo(root).DriveType!=DriveType.Fixed)
                throw new IOException("只支持本机固定盘。");
            for (FileSystemInfo part = new FileInfo(file); part!=null;
                 part = part is FileInfo ? ((FileInfo)part).Directory : ((DirectoryInfo)part).Parent)
                if ((part.Attributes & FileAttributes.ReparsePoint)!=0) throw new IOException("路径跳转。");
            var stream = new FileStream(file,FileMode.Open,FileAccess.Read,FileShare.Read);
            try
            {
                using (var sha = SHA256.Create())
                    if (!String.Equals(BitConverter.ToString(sha.ComputeHash(stream)).Replace("-",""),
                        expected,StringComparison.OrdinalIgnoreCase)) throw new IOException("入口版本变化。");
                return stream;
            }
            catch { stream.Dispose(); throw; }
        }

        /// <summary>在独立线程调用系统接口。只有接入仍有效、子会话与登录身份未变时才能投递一次。</summary>
        internal static void Start(uint child, TaskGate gate)
        {
            var thread = new Thread(delegate() { Run(child,gate); });
            thread.Name = "Maid49.Delivery";
            thread.IsBackground = true;
            thread.SetApartmentState(ApartmentState.MTA);
            thread.Start();
        }

        /// <summary>每次提交前复核会话。与操作系统交互期间发生切换，立刻终止本次请求。</summary>
        private static bool Permitted(uint child, TaskGate gate)
        {
            if (!gate.CanDeliver) return false;
            if (Sessions.Paired(child) && Sessions.Interactive()) return true;
            gate.Stop("授权桌面或登录状态已变化");
            return false;
        }

        /// <summary>投递前和回收前都核实无触发器、唯一指定路径、无额外参数及本次随机标识。</summary>
        private static bool OwnRecord(dynamic item, string name)
        {
            dynamic actual=item.Definition;
            return (string)actual.RegistrationInfo.Source==name && (int)actual.Actions.Count==1 &&
                String.Equals((string)actual.Actions[1].Path,Afu.Launcher,StringComparison.OrdinalIgnoreCase) &&
                String.IsNullOrEmpty((string)actual.Actions[1].Arguments) && (int)actual.Triggers.Count==0 &&
                (int)actual.Principal.LogonType==3 && (int)actual.Principal.RunLevel==1;
        }

        /// <summary>固定的一次性操作不允许混用账号或命令行。收回本轮记录时按随机名称、来源和操作重新核实所有权。</summary>
        private static void Run(uint child, TaskGate gate)
        {
            string name = gate.RecordName;
            dynamic folder = null;
            bool registered = false;
            try
            {
                // 编译时将本批两份入口的真实散列写入 BundlePins，不从待执行文件旁的配置读取命令。
                using (var app = Pin(Afu.Launcher,BundlePins.Launcher))
                using (var python = Pin(Afu.Python,BundlePins.Python))
                {
                    if (!Permitted(child,gate)) return;
                    dynamic service = Activator.CreateInstance(Type.GetTypeFromProgID("Schedule.Service",true));
                    service.Connect();
                    folder = service.GetFolder(@"\");
                    dynamic def = service.NewTask(0);
                    string user = Sessions.User().Value;
                    def.RegistrationInfo.Source = name;
                    def.RegistrationInfo.Description = "阿芙本次手动打开子桌面。无定时触发器。";
                    def.Principal.UserId = user;
                    def.Principal.LogonType = 3; // TASK_LOGON_INTERACTIVE_TOKEN，只使用已经登录的本人。
                    def.Principal.RunLevel = 1;  // 只在主端已经由本人提升后，沿用该用户的最高权限。
                    def.Settings.AllowDemandStart = true;
                    def.Settings.DisallowStartIfOnBatteries = false;
                    def.Settings.StopIfGoingOnBatteries = false;
                    def.Settings.ExecutionTimeLimit = "PT0S"; // 不按系统默认时限强制杀掉正在收尾的助手。
                    dynamic action = def.Actions.Create(0); // TASK_ACTION_EXEC，固定文件且参数为空。
                    action.Path = Afu.Launcher;
                    action.WorkingDirectory = Afu.Root;
                    if (!Permitted(child,gate)) return;
                    // TASK_CREATE | TASK_DONT_ADD_PRINCIPAL_ACE。仅系统和已提升的管理员能操作这条短期记录。
                    dynamic item = folder.RegisterTaskDefinition(name, def, 2 | 16, user, null, 3,
                        "D:P(A;;FA;;;SY)(A;;FA;;;BA)");
                    registered = true;
                    if (!OwnRecord(item,name)) throw new InvalidOperationException("投递信息已变化。");
                    if (!Permitted(child,gate)) return;
                    // TASK_RUN_USE_SESSION_ID=4。返回成功并不表示子端已连上，必须继续等管道核对实际进程。
                    item.RunEx(null, 4, checked((int)child), null);
                    long deadline = Sessions.GetTickCount64()+30000;
                    while (gate.CanDeliver && Sessions.GetTickCount64()<deadline) Thread.Sleep(40);
                    if (gate.CanDeliver) gate.Stop("未收到分身阿芙的身份回执，请查看子桌面");
                }
            }
            catch (Exception ex)
            {
                gate.Stop("无法投递阿芙，系统错误 0x"+ex.HResult.ToString("X8")+"。可选手动接入");
            }
            finally
            {
                if (registered)
                {
                    try
                    {
                        if (!OwnRecord(folder.GetTask(name),name))
                            throw new InvalidOperationException("本次投递标识已变化。");
                        folder.DeleteTask(name,0);
                        // 只把本机报告的 ERROR_FILE_NOT_FOUND 当成已收回，其他错误不能写成成功。
                        try
                        {
                            folder.GetTask(name);
                            throw new InvalidOperationException("启动记录仍存在。");
                        }
                        catch (Exception ex)
                        {
                            // .NET 可将相同 HRESULT 映射成 FileNotFoundException 或 COMException。
                            if (ex.HResult!=unchecked((int)0x80070002)) throw;
                        }
                    }
                    catch
                    {
                        gate.CleanupFailure = name;
                        gate.Stop("系统未确认收回本次无触发器的启动记录");
                    }
                }
                gate.DeliveryDone = true;
            }
        }
    }
}
