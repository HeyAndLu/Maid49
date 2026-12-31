using System;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Win32.SafeHandles;

namespace LocalDesk
{
    /// <summary>阿芙本地控制协议。初次接入后只传真实事件、固定状态和释放回执。</summary>
    internal static class Channel
    {
        internal const byte Hello=0x52, Released=0x43, Open=0x11, Halt=0x00, Home=0x14;
        // 查看器首帧只指明本次批准的打开模式。执行段编号由已验明身份的子端自行登记。
        internal const byte Boot = 0x12, Idle = 0x49, Game = 0x47, Attention = 0x45, Starting = 0x53;
        internal const byte Frame = 0x46, Changed = 0x58; // 可读画面与原窗口失效分开报告。
        // 0x57 只标记被核实的游戏已退出，分身连接和执行许可的状态仍由各自的消息维护。
        internal const byte GameClosed = 0x57;
        // 0x60 至 0x7F 只标记一次失焦等待，低五位区分相邻请求。0x5A 撤回按钮，不归还本轮执行段。
        internal const byte FocusFirst=0x60, FocusLast=0x7F, FocusEnd=0x5A;
        // 仅报告分身整单是否在途，覆盖任务间的空隙。与申请或归还执行段的值分离。
        internal const byte Working=0x5B, Resting=0x5C;
        // 只有本人在查看器点了打开阿芙，才在正常握手后附送一次原界面显示请求。
        internal const byte Reveal=0x13;
        // 末尾四字节为已核实的主页进程号，无主页时为零。急停不依赖任务管道。
        internal const int PacketSize = 14;
        private const int EventBufferBytes=4096;
        // 只限制本人点击切焦和显示的原始手势，绝不用于已接任务或连接寿命。
        internal const int GestureMs=750;

        /// <summary>以当前用户和实际子会话号划分管道；名称用于定位，鉴权另由系统完成。</summary>
        internal static string Name(uint child)
        {
            return "Maid49.Desk.v5." + Sessions.User().Value + "." + child;
        }

        /// <summary>只有确已完成清理才允许使用这组回执。按固定分类保留子端停止原因，不携带任意文本。</summary>
        internal static string Result(int code)
        {
            switch (code)
            {
                case Released: return "子端已结束";
                case 0x30: return "子桌面 F9";
                case 0x31: return "子桌面锁定或切换";
                case 0x32: return "原查看器进程已退出";
                case 0x33: return "执行段状态异常";
                case 0x34: return "任务通道中断";
                case 0x35: return "分身界面停止";
                case 0x36: return "子端通信中断";
                case 0x37: return "子端看护终止";
                // 分开说明过期、顺序错误和积压，不把消息报错误判为 F9。
                case 0x38: return "控制事件顺序或内容异常";
                case 0x39: return "原连接身份已失效";
                case 0x3A: return "控制事件积压超限";
                default: return null;
            }
        }

        [DllImport("kernel32.dll", SetLastError=true)]
        internal static extern bool GetNamedPipeClientSessionId(SafePipeHandle pipe, out uint id);
        [DllImport("kernel32.dll", SetLastError=true)]
        internal static extern bool GetNamedPipeClientProcessId(SafePipeHandle pipe, out uint id);
        [DllImport("kernel32.dll", SetLastError=true)]
        internal static extern bool GetNamedPipeServerSessionId(SafePipeHandle pipe, out uint id);
        [DllImport("kernel32.dll", SetLastError=true)]
        internal static extern bool GetNamedPipeServerProcessId(SafePipeHandle pipe, out uint pid);

        /// <summary>管道仅授予本用户本机读写权，限制网络令牌，禁止无关账户连接。</summary>
        internal static NamedPipeServerStream Create(uint child, string delivery)
        {
            // 手动接入保留原名称。迟到的投递只能寻找原轮次，无法连接下一次手动或自动接入。
            return Create(Name(child)+(delivery==null ? "" : "."+delivery), EventBufferBytes);
        }

        /// <summary>对执行端和重新打开的主页分别建立单实例通道，共用同用户及拒绝网络的访问约束。</summary>
        internal static NamedPipeServerStream Create(string name, int outgoing=512)
        {
            var acl = new PipeSecurity();
            acl.SetAccessRuleProtection(true, false);
            acl.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
                                                PipeAccessRights.FullControl, AccessControlType.Deny));
            acl.AddAccessRule(new PipeAccessRule(Sessions.User(), PipeAccessRights.FullControl, AccessControlType.Allow));
            return new NamedPipeServerStream(name, PipeDirection.InOut, 1,
                PipeTransmissionMode.Byte, PipeOptions.Asynchronous, 512, outgoing, acl);
        }

        /// <summary>从连接读一个字节，用 -1 标记对方退出，避免把断线误记作清理完成。</summary>
        internal static async Task<int> Reply(PipeStream pipe)
        {
            byte[] b = new byte[1];
            int n = await pipe.ReadAsync(b, 0, 1).ConfigureAwait(false);
            return n == 1 ? b[0] : -1;
        }
    }

    /// <summary>一次手动授权只接一个客户端。只处理本轮停止请求和连接状态，不读取主桌面键盘。</summary>
    internal sealed class TaskGate
    {
        private readonly uint child;
        private readonly Afu owner;
        private readonly Sessions.BoundChild binding;
        private readonly Func<bool> sameSurface;
        private readonly AutoResetEvent changed=new AutoResetEvent(false);
        private int stopTaken, abortTaken;

        /// <summary>通信线程优先接收主页停止，窗口线程随后只收尾，不再触发第二次停止。</summary>
        internal bool TakeStop() { return Interlocked.Exchange(ref stopTaken,0)!=0; }
        internal bool TakeAbort() { return Interlocked.Exchange(ref abortTaken,0)!=0; }
        private string reason;
        private volatile bool done;
        private volatile string status = "正在准备分身通道";
        private volatile bool connected, requested, granted, clean;
        // 已松键和愿意为本次注销自然退出是两种不同回执。F9 或通信异常即使已松键也不能批准注销。
        internal bool NormalRelease { get; private set; }
        // 本人明确退出时允许先停止正在执行的任务。只有子端完成收尾、松键并回复 0x43 才算正常。
        internal bool ExitRelease { get; private set; }
        // 执行端按原协议自行标记执行段。查看器只记录、展示和核对本人请求的焦点交接。
        private volatile byte requestedLock;
        // 零表示未等待，正数是当前子端提供的编号，负数是本人刚点击、仅可回显一次的同一编号。
        private int focusOffer;
        private long focusPressed;
        internal int FocusOffer { get { return Math.Max(0,Volatile.Read(ref focusOffer)); } }

        /// <summary>shown 是按钮显示时的等待编号。仅在已确认的同一执行段接受一次明确的手动点击。</summary>
        internal void ConfirmFocus(int shown)
        {
            if (shown>=Channel.FocusFirst && shown<=Channel.FocusLast && Reason==null &&
                granted && !done && requestedLock!=0 &&
                Volatile.Read(ref focusOffer)==shown)
            {
                Interlocked.Exchange(ref reveal,0L);
                Interlocked.Exchange(ref focusPressed,Sessions.GetTickCount64());
                if (Interlocked.CompareExchange(ref focusOffer,-shown,shown)==shown) Notify();
            }
        }

        private long reveal;

        /// <summary>同一显示意图合并一次。首次本人打开须先完成握手，在线点击只保留原时刻。</summary>
        internal void ShowAssistant(bool opening=false)
        {
            Interlocked.Exchange(ref reveal,opening ? -1L : Sessions.GetTickCount64());
            Notify();
        }

        /// <summary>只消费实际发生的本人点击。切回与关闭、重开主页互不代替。</summary>
        private byte ReadClick(out long stamp,out byte segment)
        {
            segment=requestedLock;
            int offer=Volatile.Read(ref focusOffer);
            stamp=Interlocked.Read(ref focusPressed);
            if (offer<0 && segment!=0 && Interlocked.CompareExchange(ref focusOffer,0,offer)==offer)
                return (byte)(-offer);
            segment=0;
            long pressed=Interlocked.Exchange(ref reveal,0L);
            stamp=pressed==-1L ? Sessions.GetTickCount64() : pressed;
            return stamp>0 && Sessions.GetTickCount64()-stamp<=Channel.GestureMs ? Channel.Reveal : (byte)0;
        }
        private readonly bool automatic, boot;
        private readonly uint expectedClient; // 子端本人直接打开时只接受该进程。零表示由原查看器入口接入。
        internal volatile bool DeliveryDone = true, GameReady, FrameReady, AttentionNeeded, StartingGame, ChildBusy;
        internal volatile string CleanupFailure;
        internal readonly string DeliveryId=Guid.NewGuid().ToString("N");
        internal string RecordName { get { return "Maid49.Child."+DeliveryId; } }
        private long deliveryStart;
        // 同一投递的已核验进程可能尚在 Windows 欢迎页。只允许延后原 Hello，不代表已授权或已接单。
        // 40 秒从原投递线程启动计时，保留 45 秒总闸内的最后 5 秒给原记录收回和放行检查。
        private volatile bool verifiedClient;
        internal bool VerifiedDelivery { get { return verifiedClient; } }
        internal long DesktopUntil { get { return Interlocked.Read(ref deliveryStart)+40000; } }
        // 调度组件卡住时不永久困住界面。超过 45 秒先停任务，再留 5 秒给组件完成清理。
        internal bool Done
        {
            get
            {
                if (!done) return false;
                if (DeliveryDone) return true;
                if (Sessions.GetTickCount64()-Interlocked.Read(ref deliveryStart)<50000) return false;
                CleanupFailure=RecordName;
                return true;
            }
        }
        internal bool CanDeliver { get { return !done && !requested && Reason==null; } }
        internal byte Wanted { get { return requestedLock; } }
        internal bool Requested { get { return requested; } }
        internal bool Released { get { return done && (!connected || clean); } }
        // 没进入握手后的交换，就没有发出操作许可。不能把这种情况说成执行器完成了松键。
        internal bool Activated { get { return connected; } }
        internal bool Granted { get { return granted; } }
        internal string Status { get { return status; } }
        internal string Reason { get { return Interlocked.CompareExchange(ref reason, null, null); } }

        /// <summary>绑定已配对的桌面编号。主窗不得将同一实例换绑到另一个桌面。</summary>
        internal TaskGate(Afu principal, uint session, bool deliver, bool launchGame,
                          Sessions.BoundChild original, Func<bool> verifySurface, uint directPid)
        {
            owner = principal;
            child = session;
            automatic = deliver;
            boot = launchGame;
            expectedClient=directPid;
            binding=original;
            sameSurface=verifySurface;
            var worker = new Thread(Run);
            worker.IsBackground = true;
            worker.Name = "Maid49.DeskGate";
            worker.Start();
        }

        private void Notify()
        {
            try { changed.Set(); }
            catch (ObjectDisposedException) { /* 本轮已经结束，不把迟到事件带到下一轮。 */ }
        }


        /// <summary>父窗口确认桌面有效后放行握手。只接受这一次 Hello。</summary>
        internal void Grant()
        {
            if (requested && Reason == null && !done) granted = true;
        }

        // 只供保留游戏的空闲断开。计时属于这一条原管道，既不续期，也不参与运行许可。
        // 本机曾在请求后约 52 秒才有子端收尾记录。收到结果立即结束，最多留一分钟。
        private long idleDrainUntil;
        internal long IdleDrainUntil { get { return Interlocked.Read(ref idleDrainUntil); } }
        internal void PrepareIdleDetach()
        {
            if (Granted && DeliveryDone && !done && Reason==null && !ChildBusy && !StartingGame && requestedLock==0)
                Interlocked.CompareExchange(ref idleDrainUntil,Sessions.GetTickCount64()+60000,0);
        }

        /// <summary>锁存首次停止原因，恢复显示或重新连接都不会再次授权。</summary>
        internal void Stop(string why)
        {
            if (why!="查看连接结束") Interlocked.Exchange(ref idleDrainUntil,0);
            if (Interlocked.CompareExchange(ref reason,why,null)==null) Notify();
        }

        /// <summary>控制线程优先接收停止。接入时限只用于原握手，执行期间不等主页和界面计时器。</summary>
        private bool Allowed(long until)
        {
            long now = Sessions.GetTickCount64();
            if (!DeliveryDone && now-Interlocked.Read(ref deliveryStart)>=45000) Stop("系统投递长时间未响应");
            if (Reason==null && owner.Take(Afu.Stop))
            {
                Stop("主界面请求停止");
                Interlocked.Exchange(ref stopTaken,1);
            }
            else if (Reason==null && owner.Take(Afu.Abort))
            {
                Stop("主端撤销请求");
                Interlocked.Exchange(ref abortTaken,1);
            }
            if (now >= until) Stop("本轮接入已超时");
            return Reason == null;
        }

        /// <summary>仅用于首次接入握手。独立收取停止和撤销，原接入期限不变。</summary>
        private bool Wait(Task task, long until)
        {
            while (!task.IsCompleted && Allowed(until)) Thread.Sleep(10);
            if (!Allowed(until)) return false;
            task.GetAwaiter().GetResult();
            return true;
        }

        /// <summary>在专用线程等待匹配的客户端并处理本轮通信，键盘消息由分身窗口处理。</summary>
        private void Run()
        {
            try
            {
                using (var pipe = Channel.Create(child,automatic ? DeliveryId : null))
                {
                    status = automatic ? "正在启动分身阿芙" : expectedClient!=0 ? "正在接入分身中的阿芙" :
                        "请在分身中以管理员身份打开本包的 49号女仆.exe，120 秒内有效";
                    var waiting=pipe.WaitForConnectionAsync();
                    if (automatic && Allowed(Int64.MaxValue))
                    {
                        Interlocked.Exchange(ref deliveryStart,Sessions.GetTickCount64());
                        DeliveryDone=false;
                        try { Delivery.Start(child,this); }
                        catch { DeliveryDone=true; throw; }
                    }
                    // 直接启动者已经运行，只留 5 秒接入。托盘手动模式仍保留 120 秒供本人打开。
                    if (!Wait(waiting, Sessions.GetTickCount64()+(expectedClient==0 ? 120000 : 5000))) return;
                    uint peer, pid;
                    if (!Channel.GetNamedPipeClientSessionId(pipe.SafePipeHandle, out peer) ||
                        !Channel.GetNamedPipeClientProcessId(pipe.SafePipeHandle, out pid) ||
                        peer != child || (expectedClient!=0 && pid!=expectedClient) ||
                        !Sessions.Paired(child) || !Sessions.Interactive())
                    { Stop("来源或父子关系不符"); return; }
                    using (var client=Process.GetProcessById(checked((int)pid)))
                    {
                        if (!Afu.IsPython(client, child)) { Stop("子端权限或程序位置不符"); return; }
                        long normal=Sessions.GetTickCount64()+3000;
                        if (automatic)
                        {
                            verifiedClient=true;
                            status="已核实本轮子端，正在等输入桌面就绪，尚未发出运行许可";
                        }
                        Task<int> ready = Channel.Reply(pipe);
                        if (!Wait(ready,automatic ? DesktopUntil : normal) || ready.Result!=Channel.Hello)
                        { Stop("接入握手不完整"); return; }
                        // 慢握手仍须在原进程、原会话上接收。未读到 Hello 时绝不置 requested。
                        if (Sessions.GetTickCount64()>=normal &&
                            (!Sessions.Paired(child) || !Sessions.Interactive() || !Afu.IsPython(client,child)))
                        { Stop("来源或父子关系不符"); return; }
                        status = "正在核实分身身份并收回本次投递";
                        requested = true;
                        long deadline = Sessions.GetTickCount64()+5000;
                        while ((!granted || !DeliveryDone) && Allowed(deadline)) Thread.Sleep(10);
                        if (!DeliveryDone || !granted || !Allowed(deadline)) return;
                        // 首次批准之后仍须核实原连接、原进程及本轮登录。等握手期间不得换进程接管。
                        if (client.HasExited || binding==null || !binding.MatchesUnlocked(child) ||
                            !sameSurface() || !Sessions.Paired(child) || !Sessions.Interactive())
                        { Stop("授权桌面或登录状态已变化"); return; }
                        using (var viewer=Process.GetCurrentProcess())
                        using (var backup=EventWaitHandle.OpenExisting(
                            String.Format(System.Globalization.CultureInfo.InvariantCulture,
                                @"Global\Maid49.DeskStop.v5.{0}.{1}.{2}",child,viewer.Id,pid),
                            EventWaitHandleRights.Modify))
                        using (owner.Witness(pid)) Exchange(pipe,client,backup);
                    }
                }
            }
            catch (Exception ex)
            {
                Stop("通信中断 0x" + ex.HResult.ToString("X8"));
                if (connected) status = "未收到释放回执，请核实子桌面";
            }
            finally
            {
                if (!connected) status = "未发出运行许可";
                done = true;
                changed.Dispose();
            }
        }

        /// <summary>仅记录子端已经开始或结束的本地执行段与固定阶段；不为任何阶段发送应答。</summary>
        private void Phase(int mark)
        {
            if (mark==Channel.Working || mark==Channel.Resting)
            {
                ChildBusy=mark==Channel.Working;
                return;
            }
            if (mark>=128 && mark<=255 || mark==Channel.Idle)
            {
                Interlocked.Exchange(ref focusOffer,0);
                requestedLock=mark==Channel.Idle ? (byte)0 : (byte)mark;
            }
            else if (mark==Channel.FocusEnd) Interlocked.Exchange(ref focusOffer,0);
            else if (mark>=Channel.FocusFirst && mark<=Channel.FocusLast && requestedLock!=0) Interlocked.Exchange(ref focusOffer,mark);
            else if (mark==Channel.Starting) { FrameReady=GameReady=AttentionNeeded=false; StartingGame=true; }
            else if (mark==Channel.Game || mark==Channel.Frame)
            { GameReady=true; FrameReady=mark==Channel.Frame; AttentionNeeded=StartingGame=false; }
            else if (mark==Channel.GameClosed)
            { FrameReady=GameReady=StartingGame=AttentionNeeded=false; }
            else if (mark==Channel.Attention || mark==Channel.Changed)
            { FrameReady=GameReady=StartingGame=false; AttentionNeeded=true; }
            else Stop("分身状态不完整");
            status=mark==Channel.GameClosed ? "游戏已正常关闭，分身保持连接" :
                AttentionNeeded ? "请在分身工具页查看启动提示" : StartingGame ? "正在分身中核实官方入口和游戏" :
                requestedLock!=0 ? "阿芙运行中" : FrameReady ? "已读到分身游戏画面" :
                GameReady ? "已核实分身游戏窗口，画面待确认" : "分身阿芙已接入";
        }

        // 只允许已明确请求的停止或真实会话失效走停止通道。管道自身出错不代表本人停止。
        private bool ExplicitStop()
        {
            string why=Reason;
            return why=="主界面请求停止" || why=="主端撤销请求" || why=="分身窗口 F9" ||
                   why=="查看连接结束" || why=="查看器即将退出" || why=="授权桌面或登录状态已变化";
        }

        private void BackupStop(EventWaitHandle backup,NamedPipeServerStream pipe,Task<int> ack,
                                bool haltWritten=false,bool idle=false)
        {
            bool sent=false;
            try { sent=backup.Set(); }
            catch (Exception ex) { status="备用停止失败 0x"+ex.HResult.ToString("X8"); }
            long until=Sessions.GetTickCount64()+1500;
            // 备用停止仍只发一次。只在完整停止帧已经写成、原端空闲时续等同一个读取任务。
            while (ack!=null && !ack.IsFaulted && !ack.IsCanceled)
            {
                long limit=haltWritten && idle && Reason=="查看连接结束" ? Math.Max(until,IdleDrainUntil) : until;
                if (Sessions.GetTickCount64()>=limit) break;
                try
                {
                    if (!ack.Wait(40)) continue;
                    if (ack.Result<0 || Channel.Result(ack.Result)!=null) break;
                    if (ack.Result!=Channel.Resting && ack.Result!=Channel.Idle && ack.Result!=Channel.FocusEnd)
                        idle=false;
                    ack=Channel.Reply(pipe);
                }
                catch (Exception) { break; }
            }
            int mark=ack!=null && ack.Status==TaskStatus.RanToCompletion ? ack.Result : -1;
            // 只认同一管道确实写成的停止。备用路径不置 ExitRelease 或 NormalRelease，不能凭此注销。
            string reply=mark==Channel.Released && !haltWritten ? null : Channel.Result(mark);
            clean=reply!=null;
            status=(sent ? "已发送备用停止" : "备用停止失败")+
                (clean ? "，子端已回报释放（"+reply+"）" : "，未收到释放回执，请核实子桌面");
        }

        /// <summary>只借用握手时验证的原进程句柄。在 Exchange 返回前始终由外层 Process 持有。</summary>
        private sealed class ChildGone : WaitHandle
        {
            internal ChildGone(Process client)
            {
                SafeWaitHandle=new SafeWaitHandle(client.Handle,false);
            }
        }

        private static byte[] EventPacket(byte kind,byte segment,long stamp,int home)
        {
            byte[] packet=new byte[Channel.PacketSize];
            packet[0]=kind;
            packet[1]=segment;
            Buffer.BlockCopy(BitConverter.GetBytes(stamp),0,packet,2,8);
            Buffer.BlockCopy(BitConverter.GetBytes(home),0,packet,10,4);
            return packet;
        }

        // Stop、Abort 由主页原事件直接唤醒。键盘停止、查看器关闭、连接失效及本人点击共用 changed。
        // 单独等待子端状态，写入暂时阻塞时也继续消费反向消息。每次只有一笔在途写入。
        private void WaitEvent(WaitHandle childGone, Task<int> ack, Task pending)
        {
            WaitHandle[] handles={owner.StopEvent,owner.AbortEvent,changed,owner.HomeChanged,
                                  ((IAsyncResult)ack).AsyncWaitHandle,childGone};
            if (pending!=null)
            {
                Array.Resize(ref handles,7);
                handles[6]=((IAsyncResult)pending).AsyncWaitHandle;
            }
            switch (WaitHandle.WaitAny(handles))
            {
                case 0:
                    Stop("主界面请求停止");
                    Interlocked.Exchange(ref stopTaken,1);
                    break;
                case 1:
                    Stop("主端撤销请求");
                    Interlocked.Exchange(ref abortTaken,1);
                    break;
                case 5:
                    // 退出通知可能紧跟最后一个应答。只有管道读完固定回执才能证明释放。
                    if (!ack.IsCompleted) ack.Wait(200);
                    if (!ack.IsCompleted || ack.Result<0 || Channel.Result(ack.Result)==null)
                        Stop("分身执行端已退出");
                    break;
            }
        }

        /// <summary>首次握手只发一次。之后仅本人操作或已验证主页变化产生事件；长任务无需任何定期下发。</summary>
        private void Exchange(NamedPipeServerStream pipe,Process client,EventWaitHandle backup)
        {
            using (var gone=new ChildGone(client))
            {
                if (!Allowed(Int64.MaxValue) || gone.WaitOne(0)) { Stop("分身执行端已退出"); return; }
                connected=true;
                status="分身阿芙已接入";
                int home=owner.PacketPid;
                Task<int> ack=Channel.Reply(pipe);
                Task outgoing=null;
                bool first=true;
                bool halted=false;
                bool idleAtHalt=false;
                bool fallback=false;
                try
                {
                    while (Allowed(Int64.MaxValue))
                    {
                        if (ack.IsCompleted)
                        {
                            int mark=ack.GetAwaiter().GetResult();
                            if (mark<0 || Channel.Result(mark)!=null) break;
                            Phase(mark);
                            ack=Channel.Reply(pipe);
                            if (!Allowed(Int64.MaxValue)) break;
                        }
                        if (outgoing!=null && outgoing.IsCompleted)
                        {
                            outgoing.GetAwaiter().GetResult();
                            outgoing=null;
                        }
                        if (outgoing==null)
                        {
                            byte tag=0, segment=0;
                            long stamp=Sessions.GetTickCount64();
                            int current=owner.PacketPid;
                            if (first) tag=boot ? Channel.Boot : Channel.Open;
                            else if (current!=home) tag=Channel.Home;
                            else tag=ReadClick(out stamp,out segment);
                            if (tag!=0)
                            {
                                if (!Allowed(Int64.MaxValue) || gone.WaitOne(0))
                                { Stop("分身执行端已退出"); break; }
                                if (first || tag==Channel.Home) home=current;
                                first=false;
                                byte[] packet=EventPacket(tag,segment,stamp,home);
                                outgoing=pipe.WriteAsync(packet,0,packet.Length);
                                continue;
                            }
                        }
                        if (!ack.IsCompleted) WaitEvent(gone,ack,outgoing);
                    }
                    if (ExplicitStop() && (!ack.IsCompleted || (ack.Result>=0 && Channel.Result(ack.Result)==null)))
                    {
                        status="已请求停止，等待释放回执";
                        if (outgoing!=null && !outgoing.Wait(250))
                        { fallback=true; BackupStop(backup,pipe,ack); return; }
                        if (!ack.IsCompleted || (ack.Result>=0 && Channel.Result(ack.Result)==null))
                        {
                            idleAtHalt=!ChildBusy && !StartingGame && requestedLock==0;
                            Task halt=pipe.WriteAsync(new byte[Channel.PacketSize],0,Channel.PacketSize);
                            if (!halt.Wait(200)) { fallback=true; BackupStop(backup,pipe,ack); return; }
                            halted=true;
                            long limit=Sessions.GetTickCount64()+4000;
                            while (Sessions.GetTickCount64()<limit)
                            {
                                if (!ack.Wait(40)) continue;
                                if (ack.Result<0 || Channel.Result(ack.Result)!=null) break;
                                if (ack.Result!=Channel.Resting && ack.Result!=Channel.Idle && ack.Result!=Channel.FocusEnd)
                                    idleAtHalt=false;
                                ack=Channel.Reply(pipe);
                            }
                            if (!ack.IsCompleted || ack.Result<0 || Channel.Result(ack.Result)==null)
                            { fallback=true; BackupStop(backup,pipe,ack,halted,idleAtHalt); return; }
                        }
                    }
                }
                catch (Exception)
                {
                    if (fallback || !ExplicitStop()) throw;
                    BackupStop(backup,pipe,ack);
                    return;
                }
                int finalMark=ack.IsCompleted ? ack.GetAwaiter().GetResult() : -1;
                string reply=finalMark>=0 ? Channel.Result(finalMark) : null;
                ExitRelease=halted && finalMark==Channel.Released;
                NormalRelease=idleAtHalt && ExitRelease;
                clean=reply!=null && (finalMark!=Channel.Released || halted);
                if (Reason==null) Stop(clean ? reply : "子端断开");
                status=clean ? "子端已回报释放" : "未收到释放回执，请核实子桌面";
            }
        }
    }
}
