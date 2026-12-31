using System;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace LocalDesk
{
    // 接口标识和 DispId 来自系统 mstscax.dll 类型库。只声明要调用的 IDispatch 成员，
    // 这样不用在目标机安装 VS、生成包装 DLL 或分发微软的 ActiveX 文件。
    [ComImport, Guid("4247E044-9271-43A9-BC49-E2AD9E855D62"), InterfaceType(ComInterfaceType.InterfaceIsIDispatch)]
    internal interface IRdp8
    {
        [DispId(1)] string Server { get; set; }
        [DispId(2)] string Domain { get; set; }
        [DispId(3)] string UserName { get; set; }
        [DispId(6)] short Connected { get; }
        [DispId(12)] int DesktopWidth { get; set; }
        [DispId(13)] int DesktopHeight { get; set; }
        [DispId(30)] void Connect();
        [DispId(31)] void Disconnect();
        [DispId(100)] int ColorDepth { get; set; }
        [DispId(102)] ISecureOptions SecuredSettings2 { get; }
        [DispId(103)] int ExtendedDisconnectReason { get; }
        [DispId(701)] IAdvancedOptions AdvancedSettings9 { get; }
    }

    /// <summary>RDP 8 的选项集。以类型库的 VT_BOOL 和 VT_UINT 声明属性。</summary>
    [ComImport, Guid("89ACB528-2557-4D16-8625-226A30E97E9A"), InterfaceType(ComInterfaceType.InterfaceIsIDispatch)]
    internal interface IAdvancedOptions
    {
        [DispId(161)] int allowBackgroundInput { get; set; }
        [DispId(184)] bool SmartSizing { get; set; }
        [DispId(189)] bool GrabFocusOnConnect { get; set; }
        [DispId(191)] bool RedirectDrives { get; set; }
        [DispId(192)] bool RedirectPrinters { get; set; }
        [DispId(193)] bool RedirectPorts { get; set; }
        [DispId(194)] bool RedirectSmartCards { get; set; }
        [DispId(206)] bool EnableAutoReconnect { get; set; }
        [DispId(213)] bool RedirectClipboard { get; set; }
        [DispId(215)] uint AudioRedirectionMode { get; set; }
        [DispId(218)] bool RedirectDevices { get; set; }
        [DispId(228)] bool AudioCaptureRedirectionMode { get; set; }
        [DispId(17)] bool EnableCredSspSupport { get; set; }
    }

    /// <summary>控制组合键在本机还是在远端处理；不使用登录口令字段。</summary>
    [ComImport, Guid("605BEFCF-39C1-45CC-A811-068FB7BE346D"), InterfaceType(ComInterfaceType.InterfaceIsIDispatch)]
    internal interface ISecureOptions
    {
        [DispId(4)] int KeyboardHookMode { get; set; }
    }

    /// <summary>IMsRdpExtendedSettings 是 IUnknown 双方法接口，顺序必须为写、读，值是 VARIANT*。</summary>
    [ComImport, Guid("302D8188-0052-4807-806A-362B628F9AC5"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface IExtendedOptions
    {
        void Put([MarshalAs(UnmanagedType.BStr)] string key, [In, MarshalAs(UnmanagedType.Struct)] ref object value);
        void Get([MarshalAs(UnmanagedType.BStr)] string key, [Out, MarshalAs(UnmanagedType.Struct)] out object value);
    }

    /// <summary>单次连接独占的 ActiveX 宿主。重连时创建新宿主，不沿用上一轮的事件或设置。</summary>
    internal sealed class Surface : AxHost
    {
        private IRdp8 client;
        private object ocx;
        private static readonly Guid RdpEvents = new Guid("336D5562-EFA8-482E-8CB3-C5C0FC7A7DB6");
        private readonly Action loggedIn;
        private readonly Action<int> disconnected, fatal, logon;
        private readonly Action<int,int> resized;
        private bool closing;
        internal bool LoggedIn { get; private set; }
        internal bool Ended { get; private set; }
        internal string Result { get; private set; }
        internal string LoginNotice { get; private set; }
        internal int SessionWidth { get; private set; }
        internal int SessionHeight { get; private set; }
        internal string Step { get; private set; }

        /// <summary>按已核对的系统类 ID 创建宿主。回调只记状态，避免在 COM 回调栈上销毁控件。</summary>
        internal Surface(string clsid) : base(clsid)
        {
            if (!EnvironmentInfo.SystemControl(clsid)) throw new InvalidOperationException("控件路径变化。");
            Step = "加载系统控件";
            loggedIn = delegate { if (!closing && !Ended) { LoggedIn=true; LoginNotice=null; } };
            disconnected = delegate(int code) { End("已断开连接，系统原因码 " + code + "。"); };
            fatal = delegate(int code) { End("控件错误 " + code + "，请检查系统远程桌面组件。"); };
            // IMsTscAxEvents 的 OnLogonError 也会报告等待登录等状态，不据单个事件重试或断开。
            logon = delegate(int code) {
                // OnLogonError 的 -2 代表登录仍在继续，0、-1、2 分别表示凭据错误、拒绝访问和其他失败。
                if (closing || Ended || LoggedIn || code==-2) return;
                LoginNotice = code==0 || code==-1 || code==2 ?
                    "Windows 未完成登录。请本人核对账户密码，或回到主端更新已保存的密码。" :
                    "Windows 正在处理登录，请查看系统提示。";
            };
            resized = delegate(int w,int h) { if (w>0 && h>0) { SessionWidth=w; SessionHeight=h; } };
        }

        /// <summary>记录一次终止原因。迟到的断连事件不能覆盖首次故障。</summary>
        private void End(string reason)
        {
            if (closing || Ended) return;
            Result = reason;
            Ended = true;
        }

        /// <summary>准备本机子会话参数。宽高为子桌面的实际像素，外层窗口的缩放不改变它。</summary>
        internal void Prepare(int width, int height)
        {
            CreateControl();
            ocx = GetOcx();
            if (ocx == null) throw new InvalidOperationException("远程桌面控件未激活。");
            client = (IRdp8)ocx;
            Step = "设置本机子会话";
            client.Server = "localhost";
            var extra = (IExtendedOptions)ocx;
            object yes = true;
            extra.Put("ConnectToChildSession", ref yes);
            VerifyLoopback();

            Step = "设置画面和缩放";
            client.DesktopWidth = width;
            client.DesktopHeight = height;
            client.ColorDepth = 32;
            var options = client.AdvancedSettings9;
            options.SmartSizing = true;
            // 100% 是游戏按物理像素识别的起点；老版本组件若拒绝，保留系统协商值。
            try
            {
                object scale = (uint)100;
                extra.Put("DesktopScaleFactor", ref scale);
                extra.Put("DeviceScaleFactor", ref scale);
            }
            catch (COMException) { /* 这两项是提示值，实际分辨率由连接后的回读决定。 */ }

            Step = "限制输入和设备重定向";
            options.EnableAutoReconnect = false;
            options.GrabFocusOnConnect = false;
            options.allowBackgroundInput = 0;
            client.SecuredSettings2.KeyboardHookMode = 0; // Windows 组合键留在主桌面。
            options.RedirectClipboard = false;
            options.RedirectDrives = false;
            options.RedirectPorts = false;
            options.RedirectPrinters = false;
            options.RedirectDevices = false;
            options.RedirectSmartCards = false;
            options.AudioCaptureRedirectionMode = false;
            options.AudioRedirectionMode = 2; // 不播放此连接的音频，不改变主机或其他程序音量。
            options.EnableCredSspSupport = true;
            if (options.RedirectClipboard || options.RedirectDrives || options.RedirectDevices ||
                options.RedirectPrinters || options.RedirectSmartCards || options.RedirectPorts ||
                !options.SmartSizing || options.GrabFocusOnConnect ||
                options.AudioCaptureRedirectionMode || options.AudioRedirectionMode != 2 ||
                options.EnableAutoReconnect || options.allowBackgroundInput != 0 ||
                client.SecuredSettings2.KeyboardHookMode != 0 || !options.EnableCredSspSupport)
                throw new InvalidOperationException("系统未接受隔离选项。");

            Step = "订阅会话事件";
            // 3 登录完成、4 断开、10 致命错误、12 远端屏幕尺寸改变。只使用本地 COM 事件。
            ComEventsHelper.Combine(ocx, RdpEvents, 3, loggedIn);
            ComEventsHelper.Combine(ocx, RdpEvents, 4, disconnected);
            ComEventsHelper.Combine(ocx, RdpEvents, 10, fatal);
            ComEventsHelper.Combine(ocx, RdpEvents, 12, resized);
            ComEventsHelper.Combine(ocx, RdpEvents, 22, logon);
            Step = "等待连接";
        }

        /// <summary>强制回读子会话标志；验证失败直接拒绝，绝不回退成常规远程桌面连接。</summary>
        private void VerifyLoopback()
        {
            VerifyLocal(client,ocx);
        }

        /// <summary>只有创建会话的原生控件并且同时满足环回标志及本机地址，才可使用本机分身凭据。</summary>
        internal static void VerifyLocal(IRdp8 client,object ocx)
        {
            if (client==null || ocx==null || !Marshal.IsComObject(ocx) || !Object.ReferenceEquals(client,ocx))
                throw new InvalidOperationException("未认证本机系统控件。");
            object check;
            ((IExtendedOptions)ocx).Get("ConnectToChildSession", out check);
            if (!(check is bool) || !(bool)check ||
                !String.Equals(client.Server, "localhost", StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("本机子会话开关未生效。");
        }

        /// <summary>每轮主动连接仅向本机系统控件提交一次本人保存的条目。没有条目时沿用系统登录。</summary>
        internal void Start(Func<bool> cancelled)
        {
            Step = "核对分身登录设置";
            VerifyLoopback();
            if (!Sessions.Interactive()) throw new InvalidOperationException("请回到当前主桌面。");
            if (cancelled()) throw new OperationCanceledException();
            TwinLogin.Apply(client,ocx);
            Step = "连接本机子会话";
            VerifyLoopback();
            if (!Sessions.Interactive() || cancelled()) throw new OperationCanceledException();
            client.Connect();
        }

        /// <summary>读取断连扩展码。控件已失效时保留原始原因，避免二次异常。</summary>
        internal string Disconnection()
        {
            try
            {
                int code=client.ExtendedDisconnectReason;
                return Result+(code!=0 ? "扩展码 "+code+"。" : "");
            }
            catch (COMException) { return Result; }
        }

        /// <summary>连接值 1 只表示传输建立；还需登录或 Shell 证据和 WTS 父子配对才允许接入任务。</summary>
        internal bool Connected()
        {
            if (Ended || client == null || client.Connected != 1) return false;
            if (SessionWidth == 0 || SessionHeight == 0)
            {
                SessionWidth = client.DesktopWidth;
                SessionHeight = client.DesktopHeight;
            }
            return true;
        }

        /// <summary>先解绑本轮事件，再断开控件。父窗口不注销子会话，不关闭里面的其他程序。</summary>
        protected override void Dispose(bool disposing)
        {
            if (disposing && !closing)
            {
                closing = true;
                if (ocx != null)
                {
                    Unsubscribe(3, loggedIn);
                    Unsubscribe(4, disconnected);
                    Unsubscribe(10, fatal);
                    Unsubscribe(12, resized);
                    Unsubscribe(22, logon);
                    try { if (client != null && client.Connected != 0) client.Disconnect(); }
                    catch (COMException) { /* 已断开的控件可能先于窗体销毁，继续释放宿主。 */ }
                }
                client = null;
                ocx = null;
            }
            base.Dispose(disposing);
        }

        /// <summary>按注册时的编号与委托移除事件，兼容尚未完成订阅的初始化失败路径。</summary>
        private void Unsubscribe(int id, Delegate handler)
        {
            try { ComEventsHelper.Remove(ocx, RdpEvents, id, handler); }
            catch (COMException) { /* 连接点已由系统销毁。 */ }
        }
    }
}
