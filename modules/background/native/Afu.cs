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
        // 只报告接回服务发生异常。它没有命令、身份内容或停止原执行端的权限。
        internal const int RejoinFailed=SwitchDenied+1;
        // 显式退出只发本轮布尔请求，不接收目标编号。后面三个回执常驻到查看器退出。
        internal const int ExitWithLogoff=RejoinFailed+1, AutoClosing=ExitWithLogoff+1,
                           AutoSent=AutoClosing+1, AutoGone=AutoSent+1, ExitDeclined=AutoGone+1;
        private readonly EventWaitHandle[] events = new EventWaitHandle[ExitDeclined+1];
        private readonly object ownerSync=new object();
        private Process owner;
        private readonly string prefix;
        private readonly byte[] identity;
        private readonly NamedPipeServerStream homes;
        private volatile bool disposed;
        // 分身直接双击入口时，既有接回管道只承接一次短时的手动接入申请。不能代领主页按钮。
        private uint directPid, directSession;
        private long directUntil;
        private int directEpoch;

        /// <summary>停止前已排队或还在等待握手的接入都失效。本人随后仍可从子桌面重新打开。</summary>
        internal void RevokeDirect()
        {
            lock (ownerSync) { ++directEpoch; directPid=0; }
        }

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
        /// <summary>仅发布已经过身份复查的主页实例。重接锁暂忙不会造成断开。</summary>
        private sealed class Home
        {
            internal readonly int Pid;
            internal int Ended;
            internal Home(int pid) { Pid=pid; }
        }
        private volatile Home published;
        private readonly AutoResetEvent changedHome=new AutoResetEvent(false);
        internal WaitHandle HomeChanged { get { return changedHome; } }
        internal WaitHandle StopEvent { get { return events[Stop]; } }
        internal WaitHandle AbortEvent { get { return events[Abort]; } }
        internal int PacketPid
        {
            get
            {
                Home item=published;
                return item!=null && Volatile.Read(ref item.Ended)==0 ? item.Pid : 0;
            }
        }

        private void PublishHome(Process verified)
        {
            // 每轮退出通知只撤下自己的身份，不因迟到回调清空已经重新接入的另一轮。
            var item=new Home(verified.Id);
            verified.Exited+=delegate {
                Interlocked.Exchange(ref item.Ended,1);
                if (published==item && !disposed) NotifyHome();
            };
            verified.EnableRaisingEvents=true;
            if (verified.HasExited) Interlocked.Exchange(ref item.Ended,1);
            published=item;
            NotifyHome();
        }

        private void NotifyHome()
        {
            try { changedHome.Set(); }
            catch (ObjectDisposedException) { /* 查看器已经退出，迟到的主页退出通知不再投递。 */ }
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
                PublishHome(owner);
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
            bool reported=false;
            while (!disposed)
            {
                try
                {
                    homes.WaitForConnection();
                    if (!disposed) { BindHome(); reported=false; }
                }
                catch (Exception)
                {
                    // 对方可能在任一阶段退出。一次异常不能中断现有执行端，也不能反复抢占处理器。
                    lock (ownerSync)
                    {
                        if (!disposed && !reported)
                        {
                            Mark(RejoinFailed,true);
                            reported=true;
                        }
                    }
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
                int epoch;
                lock (ownerSync) epoch=directEpoch;
                if (!Sessions.Paired(session) || !Sessions.Interactive() || !Response(0x65)) return;
                using (var client=Process.GetProcessById((int)pid))
                {
                    if (!IsPython(client,session) || !Sessions.Paired(session)) return;
                    lock (ownerSync)
                        if (disposed || epoch!=directEpoch || directPid!=0 || client.HasExited) return;
                    // 只有原进程完成最后确认才发布申请，停止或超时后的半握手不能再挂接。
                    long until=Sessions.GetTickCount64()+1500; // 确认也要占用原来的十轮刷新时限。
                    homes.WriteByte(0x66);
                    if (!Response(0x67) || !Sessions.Paired(session) || !Sessions.Interactive()) return;
                    lock (ownerSync)
                    {
                        if (disposed || epoch!=directEpoch || directPid!=0 || client.HasExited || Sessions.GetTickCount64()>until) return;
                        directPid=pid;
                        directSession=session;
                        directUntil=until;
                    }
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
                    Mark(Attach,false);
                    // 新主页只接回状态。旧主页尚未消费的查看、置底、切换和注销询问均不能跨次执行。
                    // 停止、撤销和原终态继续保留，不能因主页重新打开而失效。
                    Mark(Show,false);
                    Mark(Back,false);
                    Mark(PrepareBack,false);
                    Mark(SwitchFront,false);
                    Mark(AskLogoff,false);
                    Mark(LeaveForLogoff,false);
                    Mark(ExitWithLogoff,false);
                    Mark(ExitDeclined,false);
                    PublishHome(next);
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
            // 详细阶段和系统返回码只在原查看器显示，主页仍接收既有的“分身接入超时”事件。
            if (reason!=null && reason.StartsWith(Delivery.IdentityTimeout,StringComparison.Ordinal)) return 10;
            if (reason!=null && reason.StartsWith("分身会话核实异常 ",StringComparison.Ordinal)) return 7;
            switch (reason)
            {
                case "分身窗口 F9": case "子桌面 F9": return 0;
                // 普通缩小、主页未启动和进度延迟均不产生停止回执。
                case "原查看器进程已退出": return 1;
                case "原连接身份已失效": return 3;
                case "主界面请求停止": return 2;
                case "子桌面锁定或切换": case "桌面状态改变": return 4;
                case "分身画面不可用": case "原分身控件已失效": case "执行段状态异常": return 5;
                case "授权桌面或登录状态已变化": return 6;
                case "控制事件顺序或内容异常": case "控制事件积压超限": return 7;
                case "分身状态不完整": case "任务通道中断": return 7;
                case "分身界面停止": return 8;
                case "子端看护终止": return 9;
                case "系统投递长时间未响应": case "本轮接入已超时": return 10;
                case "接入握手不完整": case "来源或父子关系不符": case "子端权限或程序位置不符": return 11;
                case "连接未完成": case "主端撤销请求": return 12;
                case "子端断开": case "子端通信中断": return 13;
                case "查看连接结束": case "请求断开": case "查看器即将退出": return 14;
                case "子端已结束": case "分身执行端已退出": return 15;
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
            // 先撤销本单的重接资格，再发表终态。晚到的按钮没有在途位，不能替代新授权。
            Mark(HostRunning,false);
            Mark(Attach,false);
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
            changedHome.Dispose();
            if (homes!=null) homes.Dispose();
            foreach (var item in events) if (item!=null) item.Dispose();
        }
    }

    /// <summary>在用户本次点击后向已经核实的交互子会话投递固定启动器。没有触发器、密码或常驻服务。</summary>
    internal static class Delivery
    {
        internal const string IdentityTimeout = "未收到分身阿芙的身份回执";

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
            // 核对系统会话可能跨过停止事件，回到提交处只认仍有效的原轮次。
            if (Sessions.Paired(child) && Sessions.Interactive()) return gate.CanDeliver;
            gate.Stop("授权桌面或登录状态已变化");
            return false;
        }

        /// <summary>投递前和回收前均核对同一记录、唯一指定路径和本次唯一参数，不接受其他操作。</summary>
        private static bool OwnRecord(dynamic item, string name, string arguments)
        {
            dynamic actual=item.Definition;
            return (string)actual.RegistrationInfo.Source==name && (int)actual.Actions.Count==1 &&
                String.Equals((string)actual.Actions[1].Path,Afu.Launcher,StringComparison.OrdinalIgnoreCase) &&
                String.Equals((string)actual.Actions[1].Arguments,arguments,StringComparison.Ordinal) &&
                (int)actual.Triggers.Count==0 &&
                (int)actual.Principal.LogonType==3 && (int)actual.Principal.RunLevel==1;
        }

        /// <summary>仅在握手迟到时查看本轮新建记录。系统运行状态不能代替管道鉴权，也不证明可以再次投递。</summary>
        private static void WaitForIdentity(TaskGate gate, object record, long started, long submitted)
        {
            long accepted=Sessions.GetTickCount64();
            string timing="准备 "+(submitted-started)+" ms，投递 "+(accepted-submitted)+" ms";
            string sample="未取得调度状态", firstError="";
            // 正常握手不额外查询系统。慢启动按 4、8、16 秒取样，原 30 秒截止前留一份近况。
            // 观察与收回仍在同一投递线程，主端停止和 F9 由原通道独立处理。
            foreach (int offset in new int[] {4000,8000,16000,29000,30000})
            {
                long due=accepted+offset;
                while (gate.CanDeliver && Sessions.GetTickCount64()<due) Thread.Sleep(40);
                if (!gate.CanDeliver) return;
                // 已验证原管道的子端只等同一次 Hello。继续锁定原文件与本轮记录，绝不再次 RunEx。
                // 未见匹配进程时仍按原调度采样和 30 秒上限判断，F9 或主端停止会撤销 CanDeliver。
                if (gate.VerifiedDelivery)
                {
                    while (gate.CanDeliver && Sessions.GetTickCount64()<gate.DesktopUntil) Thread.Sleep(40);
                    if (gate.CanDeliver) gate.Stop("本轮接入已超时");
                    return;
                }
                long elapsed=Sessions.GetTickCount64()-accepted;
                if (elapsed>=30000)
                {
                    if (gate.CanDeliver)
                        gate.Stop(IdentityTimeout+"（"+timing+"，等待 "+elapsed+" ms，"+sample+firstError+"）");
                    return;
                }
                try
                {
                    dynamic item=record;
                    int state=(int)item.State; // TASK_STATE，2 排队、4 运行、3 无排队或运行实例。
                    if (!gate.CanDeliver) return;
                    string status=state==2 ? "排队中" : state==4 ? "运行中" : state==3 ? "空闲" :
                                  state==1 ? "已禁用" : "状态未知";
                    if (state==3 || state==1)
                    {
                        int result=(int)item.LastTaskResult;
                        status+=result==0x41303 ? "，尚无运行记录" : "，结果 0x"+result.ToString("X8");
                        // Launcher.cs 参数错误 2、运行环境 78、分身入口 79 或失败 HRESULT。
                        // 79 包括启动器和 Python 的多种错误，不能据此推断身份不符。空闲或零值也不能证明失败。
                        if (result==2 || result==78 || result==79 || result<0)
                        {
                            if (gate.CanDeliver)
                                gate.Stop("分身启动返回失败，未收到身份回执（"+timing+"，等待 "+
                                    (Sessions.GetTickCount64()-accepted)+" ms，"+status+firstError+"）");
                            return;
                        }
                    }
                    sample=(Sessions.GetTickCount64()-accepted)+" ms 时"+status;
                }
                catch (Exception ex)
                {
                    // 诊断读取失败不能撤销正在完成的握手，也不能覆盖先到的停止原因。
                    if (firstError.Length==0)
                        firstError="，"+(Sessions.GetTickCount64()-accepted)+" ms 时读取状态失败 0x"+ex.HResult.ToString("X8");
                }
            }
        }

        /// <summary>固定的一次性操作不允许混用账号或命令行。收回本轮记录时按随机名称、来源和操作重新核实所有权。</summary>
        private static void Run(uint child, TaskGate gate)
        {
            string name = gate.RecordName;
            string arguments = "--desk-delivery "+gate.DeliveryId;
            dynamic folder = null;
            bool registrationAttempted = false;
            long started=Sessions.GetTickCount64();
            string stage="核对入口";
            try
            {
                // 编译时将本批两份入口的真实散列写入 BundlePins，不从待执行文件旁的配置读取命令。
                using (var app = Pin(Afu.Launcher,BundlePins.Launcher))
                using (var python = Pin(Afu.Python,BundlePins.Python))
                {
                    if (!Permitted(child,gate)) return;
                    stage="连接调度服务";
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
                    dynamic action = def.Actions.Create(0); // TASK_ACTION_EXEC，仅限固定入口和本次接入编号。
                    action.Path = Afu.Launcher;
                    action.Arguments = arguments;
                    action.WorkingDirectory = Afu.Root;
                    if (!Permitted(child,gate)) return;
                    // TASK_CREATE | TASK_DONT_ADD_PRINCIPAL_ACE。仅系统和已提升的管理员能操作这条短期记录。
                    // 服务端可能已经登记而调用方未收到返回。无论结果如何都只核对本轮唯一记录。
                    stage="登记启动记录";
                    registrationAttempted = true;
                    dynamic item = folder.RegisterTaskDefinition(name, def, 2 | 16, user, null, 3,
                        "D:P(A;;FA;;;SY)(A;;FA;;;BA)");
                    stage="核对启动记录";
                    if (!OwnRecord(item,name,arguments)) throw new InvalidOperationException("投递信息已变化。");
                    if (!Permitted(child,gate)) return;
                    // TASK_RUN_USE_SESSION_ID=4。返回成功并不表示子端已连上，必须继续等管道核对实际进程。
                    stage="启动请求送达未确认";
                    long submitted=Sessions.GetTickCount64();
                    item.RunEx(null, 4, checked((int)child), null);
                    stage="等待身份回执";
                    WaitForIdentity(gate,(object)item,started,submitted);
                }
            }
            catch (Exception ex)
            {
                gate.Stop("分身接入异常（"+stage+"，耗时 "+(Sessions.GetTickCount64()-started)+
                    " ms，系统错误 0x"+ex.HResult.ToString("X8")+"）");
            }
            finally
            {
                if (registrationAttempted)
                {
                    try
                    {
                        dynamic current=null;
                        try
                        {
                            current=folder.GetTask(name);
                            if (current==null) throw new InvalidOperationException("本次启动记录未核实。");
                        }
                        catch (Exception ex)
                        {
                            if (ex.HResult!=unchecked((int)0x80070002)) throw;
                        }
                        if (current!=null)
                        {
                            if (!OwnRecord(current,name,arguments))
                                throw new InvalidOperationException("本次投递标识已变化。");
                            folder.DeleteTask(name,0);
                            try
                            {
                                folder.GetTask(name);
                                throw new InvalidOperationException("启动记录仍存在。");
                            }
                            catch (Exception ex)
                            {
                                // 只认系统明确返回的 ERROR_FILE_NOT_FOUND。
                                if (ex.HResult!=unchecked((int)0x80070002)) throw;
                            }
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
