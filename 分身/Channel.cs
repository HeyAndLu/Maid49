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
    /// <summary>阿芙子端协议。只传固定的状态、心跳和回执，不传文件名、凭据或键鼠命令。</summary>
    internal static class Channel
    {
        // 固定协议字节分别表示客户端已就绪、已清理、主端继续、主端停止。
        internal const byte Hello = 0x52, Released = 0x43, Pulse = 0x11, Halt = 0x00;
        // 第一字节区分普通接入和本轮一键打开游戏，第二字节回显本轮执行段编号，最后是系统毫秒。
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
        internal const int Lifetime = 750;        // 子端只能用最近 750 毫秒内发出的真实心跳。

        /// <summary>以当前用户和实际子会话号划分管道；名称用于定位，鉴权另由系统完成。</summary>
        internal static string Name(uint child)
        {
            return "Maid49.Desk.v4." + Sessions.User().Value + "." + child;
        }

        /// <summary>只有确已完成清理才允许使用这组回执。按固定分类保留子端停止原因，不携带任意文本。</summary>
        internal static string Result(int code)
        {
            switch (code)
            {
                case Released: return "子端已结束";
                case 0x30: return "子桌面 F9";
                case 0x31: return "子桌面锁定或切换";
                case 0x32: return "子端等待心跳超时";
                case 0x33: return "执行段确认中断";
                case 0x34: return "任务通道中断";
                case 0x35: return "分身界面停止";
                case 0x36: return "子端通信中断";
                case 0x37: return "子端看护终止";
                // 分开说明过期、顺序错误和积压，不把消息报错误判为 F9。
                case 0x38: return "分身心跳顺序或内容异常";
                case 0x39: return "输入前未等到新心跳";
                case 0x3A: return "分身心跳积压超限";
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
        internal static NamedPipeServerStream Create(uint child)
        {
            return Create(Name(child));
        }

        /// <summary>对执行端和重新打开的主页分别建立单实例通道，共用同用户及拒绝网络的访问约束。</summary>
        internal static NamedPipeServerStream Create(string name)
        {
            var acl = new PipeSecurity();
            acl.SetAccessRuleProtection(true, false);
            acl.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(WellKnownSidType.NetworkSid, null),
                                                PipeAccessRights.FullControl, AccessControlType.Deny));
            acl.AddAccessRule(new PipeAccessRule(Sessions.User(), PipeAccessRights.FullControl, AccessControlType.Allow));
            return new NamedPipeServerStream(name, PipeDirection.InOut, 1,
                PipeTransmissionMode.Byte, PipeOptions.Asynchronous, 512, 512, acl);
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
        private long seen;
        // 常规刷新为 150 毫秒。连续漏两次就请求窗口复查，漏三次后逐帧向系统核实原控件。
        // 超过四个输入有效期仍无法从原控件取得完整复核时，撤销接入并报告独立的首因。
        private const int WakeMs=300, NativeMs=450, ReviewMs=4*Channel.Lifetime;
        private readonly Action<TaskGate> wake;
        private readonly Func<bool> sameSurface;
        private long nextWake;
        private int stopTaken;

        /// <summary>通信线程优先接收主页停止，窗口线程随后只收尾，不再触发第二次停止。</summary>
        internal bool TakeStop() { return Interlocked.Exchange(ref stopTaken,0)!=0; }
        private string reason;
        private volatile bool done;
        private volatile string status = "正在准备分身通道";
        private volatile bool connected, requested, granted, clean;
        // 已松键和愿意为本次注销自然退出是两种不同回执。F9 或通信异常即使已松键也不能批准注销。
        internal bool NormalRelease { get; private set; }
        // 最高位恒为 1，零表示当前没有执行段。两端对齐执行编号，不屏蔽远程桌面的原生输入。
        private volatile byte requestedLock, activeLock;
        // 同一控件临时不可交互时暂停续发。原有 750 毫秒期限、主界面停止帧和执行段编号都不变。
        private volatile bool observingSurface;
        internal void HoldSurface() { observingSurface=true; }
        // 零表示未等待，正数是当前子端提供的编号，负数是本人刚点击、仅可回显一次的同一编号。
        private int focusOffer;
        internal int FocusOffer { get { return Math.Max(0,Volatile.Read(ref focusOffer)); } }

        /// <summary>shown 是按钮显示时的等待编号。仅在已确认的同一执行段接受一次明确的手动点击。</summary>
        internal void ConfirmFocus(int shown)
        {
            if (shown>=Channel.FocusFirst && shown<=Channel.FocusLast && Reason==null &&
                granted && !done && activeLock!=0 && activeLock==requestedLock)
                Interlocked.CompareExchange(ref focusOffer,-shown,shown);
        }

        private int reveal;
        private bool introduced;

        /// <summary>只登记显示原界面的请求。无任务参数，和启动、急停、切回游戏三类操作分离。</summary>
        internal void ShowAssistant() { Interlocked.Exchange(ref reveal,1); }

        /// <summary>返回本次心跳类型。只回显本人点过的等待编号，保留原执行段编号，不发送窗口句柄或输入。</summary>
        private byte PulseKind()
        {
            int value=Volatile.Read(ref focusOffer);
            if (value<0 && activeLock!=0 && activeLock==requestedLock &&
                Interlocked.CompareExchange(ref focusOffer,0,value)==value)
                return (byte)(-value);
            // 已确认的切回先送达。单独的显示位不取代任何执行编号，也不依赖主页是否在线。
            if (introduced && Interlocked.Exchange(ref reveal,0)!=0) return Channel.Reveal;
            return boot ? Channel.Boot : Channel.Pulse;
        }
        private readonly bool automatic, boot;
        private readonly uint expectedClient; // 子端本人直接打开时只接受该进程。零表示由原查看器入口接入。
        internal volatile bool DeliveryDone = true, GameReady, FrameReady, AttentionNeeded, StartingGame, ChildBusy;
        internal volatile string CleanupFailure;
        internal readonly string RecordName="Maid49.Child."+Guid.NewGuid().ToString("N");
        private long deliveryStart;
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
        internal void Confirm(byte ticket) { activeLock=ticket; observingSurface=false; }
        internal bool Requested { get { return requested; } }
        internal bool Released { get { return done && (!connected || clean); } }
        // 没进入握手后的交换，就没有发出操作许可。不能把这种情况说成执行器完成了松键。
        internal bool Activated { get { return connected; } }
        internal bool Granted { get { return granted; } }
        internal string Status { get { return status; } }
        internal string Reason { get { return Interlocked.CompareExchange(ref reason, null, null); } }

        /// <summary>绑定已配对的桌面编号。主窗不得将同一实例换绑到另一个桌面。</summary>
        internal TaskGate(Afu principal, uint session, bool deliver, bool launchGame,
                          Action<TaskGate> requestReview, Func<bool> verifySurface, uint directPid)
        {
            owner = principal;
            child = session;
            automatic = deliver;
            boot = launchGame;
            expectedClient=directPid;
            wake=requestReview;
            sameSurface=verifySurface;
            Beat();
            var worker = new Thread(Run);
            worker.IsBackground = true;
            worker.Name = "Maid49.DeskGate";
            worker.Start();
        }

        /// <summary>只有查看器界面线程确认控件和子会话仍正常时才更新时间。</summary>
        internal void Beat() { Interlocked.Exchange(ref seen, Sessions.GetTickCount64()); }

        /// <summary>父窗口确认桌面有效后放行握手。每个执行段另用独立的编号确认。</summary>
        internal void Grant()
        {
            if (requested && Reason == null && !done) granted = true;
        }

        /// <summary>锁存首次停止原因，恢复显示或重新连接都不会再次授权。</summary>
        internal void Stop(string why) { Interlocked.CompareExchange(ref reason, why, null); }

        /// <summary>主界面停止直接走通信线程。短暂漏刷先请求完整复核，不在第一次定时器延误时结束整单。</summary>
        private bool Allowed(long until)
        {
            long now = Sessions.GetTickCount64();
            if (!DeliveryDone && now-Interlocked.Read(ref deliveryStart)>=45000) Stop("系统投递长时间未响应");
            if (Reason==null && owner.Take(Afu.Stop))
            {
                Stop("主界面请求停止");
                Interlocked.Exchange(ref stopTaken,1);
            }
            long gap=now-Interlocked.Read(ref seen);
            if (gap>=WakeMs && now>=nextWake && Reason==null)
            {
                nextWake=now+150;
                wake(this);
            }
            if (gap>=ReviewMs) Stop("查看器连续复核超时");
            if (now >= until) Stop("本轮接入已超时");
            return Reason == null;
        }

        /// <summary>等待一次连接或握手，约每 10ms 检查一次停止请求和心跳，避免阻塞界面。</summary>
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
                using (var pipe = Channel.Create(child))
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
                        if (!Afu.IsPython(client, child)) { Stop("子端权限或程序位置不符"); return; }
                    Task<int> ready = Channel.Reply(pipe);
                    if (!Wait(ready, Sessions.GetTickCount64()+3000) || ready.Result != Channel.Hello)
                    { Stop("接入握手不完整"); return; }
                    status = "正在核实分身身份并收回本次投递";
                    requested = true;
                    long deadline = Sessions.GetTickCount64()+5000;
                    while ((!granted || !DeliveryDone) && Allowed(deadline)) Thread.Sleep(10);
                    if (!DeliveryDone || !granted || !Allowed(deadline)) return;
                    using (owner.Witness(pid)) Exchange(pipe);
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
            }
        }

        /// <summary>子端只能申请或归还执行段编号或报告固定阶段，未知字节一律收回本次接入。</summary>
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
            else if (mark>=Channel.FocusFirst && mark<=Channel.FocusLast && requestedLock!=0 &&
                     requestedLock==activeLock) Interlocked.Exchange(ref focusOffer,mark);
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

        /// <summary>发送单调时钟心跳，读取客户端释放回执。管道堵塞、窗口失活均让许可失效。</summary>
        private void Exchange(NamedPipeServerStream pipe)
        {
            connected = true;
            status = "分身阿芙已接入";
            Task<int> ack = Channel.Reply(pipe);
            long next = 0;
            // 接入后按实际连接和急停信号结束，不给合法的长任务另设时限。
            const long until = Int64.MaxValue;
            while (Allowed(until))
            {
                if (ack.IsCompleted)
                {
                    int mark=ack.GetAwaiter().GetResult();
                    if (mark<0 || Channel.Result(mark)!=null) break;
                    Phase(mark);
                    ack=Channel.Reply(pipe);
                    continue;
                }
                long now = Sessions.GetTickCount64();
                if (!observingSurface && now >= next)
                {
                    bool late=now-Interlocked.Read(ref seen)>=NativeMs;
                    if (late)
                    {
                        // 只给原有会话和已经确认的执行段续发，不用缓存的控件状态，不在后台确认新编号或切回焦点。
                        // 当前台查看器未及时处理键盘时也不续发，避免绕过焦点内 F9。
                        next=now+100;
                        if (activeLock!=requestedLock || !sameSurface() ||
                            !Sessions.Paired(child) || !Sessions.Interactive()) continue;
                        now=Sessions.GetTickCount64();
                        if (!Allowed(until) || observingSurface || activeLock!=requestedLock || !sameSurface()) continue;
                    }
                    byte[] packet = new byte[Channel.PacketSize];
                    packet[0] = late ? (boot ? Channel.Boot : Channel.Pulse) : PulseKind();
                    introduced=true;
                    packet[1] = activeLock;
                    Buffer.BlockCopy(BitConverter.GetBytes(now), 0, packet, 2, 8);
                    Buffer.BlockCopy(BitConverter.GetBytes(owner.MainPid), 0, packet, 10, 4);
                    if (!Allowed(until)) break;
                    Task sent = pipe.WriteAsync(packet, 0, packet.Length);
                    if (!Wait(sent, now + 250))
                    {
                        // 停止请求可能恰好与已完成的写入重合。这时仍应发停止帧并等回执。
                        // 若写入确实堵塞，不在同一管道追加第二帧，直接断开以使客户端失效。
                        if (sent.Status==TaskStatus.RanToCompletion) break;
                        status = "许可已撤销，未收到释放回执";
                        return;
                    }
                    next = now + 100;
                }
                Thread.Sleep(10);
            }
            if (!ack.IsCompleted || (ack.Result>=0 && Channel.Result(ack.Result)==null))
            {
                // 停止帧只允许出现一次；不得等待管道排空而拖住主窗口。
                status = "已撤销许可，等待释放回执";
                Task halt = pipe.WriteAsync(new byte[Channel.PacketSize], 0, Channel.PacketSize);
                if (!halt.Wait(200)) { status = "停止帧未送达，请核实子桌面"; return; }
                // 停止的同一瞬间可能刚收到阶段通知，排完它们再等真正的释放回执。
                long limit=Sessions.GetTickCount64()+4000;
                while (Sessions.GetTickCount64()<limit)
                {
                    if (!ack.Wait(40)) continue;
                    if (ack.Result<0 || Channel.Result(ack.Result)!=null) break;
                    ack=Channel.Reply(pipe);
                }
            }
            int finalMark=ack.IsCompleted ? ack.GetAwaiter().GetResult() : -1;
            string reply=finalMark>=0 ? Channel.Result(finalMark) : null;
            NormalRelease=finalMark==Channel.Released;
            clean = reply!=null;
            // 查看器先收到本人停止时保留首次原因。只有子端先退出才使用子端的分类。
            if (Reason == null) Stop(reply ?? "子端断开");
            status = clean ? "子端已回报释放" : "未收到释放回执，请核实子桌面";
        }
    }
}
