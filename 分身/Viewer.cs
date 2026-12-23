using System;
using System.ComponentModel;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Runtime.InteropServices;
using System.ServiceProcess;
using System.Text;
using System.Threading.Tasks;
using System.Windows.Forms;

namespace LocalDesk
{
    /// <summary>主桌面的唯一查看器。只有显式点击才会连接、开放接入或修改系统开关。</summary>
    internal sealed class Viewer : Form, IMessageFilter
    {
        // 颜色分为标题、说明、强调和底色，视图始终采用高对比度的深色边框。
        // 与阿芙主界面使用相同的领口、缎带和象牙白配色。只作用于查看器外框。
        private static readonly Color Ink = Color.FromArgb(40,37,50);
        private static readonly Color Faded = Color.FromArgb(108,99,113);
        private static readonly Color Ribbon = Color.FromArgb(164,62,82);
        private static readonly Color Paper = Color.FromArgb(246,243,241);
        private readonly float scale;
        private readonly Label title, state, hint, details, subtitle, identity, privacy, body, sizeText;
        private readonly Panel home = new Panel(), monitor = new Panel(), card = new Panel();
        private readonly ComboBox size = new ComboBox();
        private readonly Button connect, settings, refresh, behind, access, disconnect, logoff;
        private readonly Timer timer = new Timer();
        private readonly NotifyIcon tray = new NotifyIcon();
        private readonly ContextMenuStrip menu = new ContextMenuStrip();
        private readonly Label divider = new Label();
        private EnvironmentInfo info;
        private Surface surface;
        private TaskGate gate;
        private readonly Afu owner;
        private bool firstBoot, firstAssistant, pendingExit, lastAttention, cleanupFault;
        // 本轮由主阿芙确认后的专用退出请求。查看器仍然只负责断开，不执行系统注销。
        private bool leaveForLogoff;
        // 置底只在操作成功且没有再次激活或最小化时有效。连接确认框期间不再接收第二次连接。
        private bool preparing, connecting, placedBehind;
        // 四次置底核实跨越至少三个 150 毫秒的刷新周期，覆盖首次激活的短暂切换。
        // 最多四次实际放置。成功后逐帧回读四次，失败清掉连续计数，不靠反复切焦点维持结论。
        private int parkTries, parkStable;
        private const int ParkSamples=4;
        // 仅原控件短时间禁用可等三个刷新间隔（450 毫秒）。不续发许可，不把断线或换控件归为绘制抖动。
        private int surfaceMisses;
        private long nextSurfaceCheck;
        private IntPtr activeSurface;
        private const int SurfaceRetries=3;
        private int shownFocus; // 窗口当前显示的手动切回编号，零代表正常的启动入口。
        private volatile bool cancelled;
        private volatile int preparation;
        private uint child = Sessions.None, reconnectId = Sessions.None;
        // 只追踪本窗口刚刚断开的原桌面。Win10 上控件退出早于系统报出断开，不能长期沿用第一帧的活动状态。
        // 复用现有界面时钟，约每三个刷新周期复查一次，最长与主端等待释放的 12 秒一致。
        private const int DetachSampleMs=450, DetachWindowMs=12000;
        private uint detachedCandidate=Sessions.None;
        private long detachNext, detachUntil;
        private long started;
        private bool exiting, paired, ending, minimized, executing, lastClean = true;
        // 只有任务占用和待恢复状态，远程控件始终由系统直接分发输入。
        private bool restoreQueued;
        private string result = "";
        private int requestedWidth, requestedHeight;
        // 1920×1080 的子桌面放不下同大的带框客户区，实机回退到了 1600×1000。
        // 默认给标题栏、任务栏和窗外日志留空间。只设置本次子桌面，不改主屏或游戏安装配置。
        private readonly int[] widths = { 2560, 1920, 1600, 1280 };
        private readonly Color backdrop = Color.FromArgb(14,27,40);

        [DllImport("user32.dll", SetLastError=true)]
        private static extern bool SetWindowPos(IntPtr w, IntPtr after, int x, int y, int width, int height, uint flags);
        [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr hwnd, int command);
        [DllImport("user32.dll")] private static extern bool IsWindowEnabled(IntPtr hwnd);
        [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr window);
        [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr window);
        [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
        [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr window,uint command);
        [DllImport("user32.dll",CharSet=CharSet.Unicode)] private static extern int GetClassName(IntPtr window,StringBuilder name,int capacity);
        [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
        [DllImport("user32.dll")] private static extern bool IsChild(IntPtr parent, IntPtr window);

        /// <summary>只处理投给本分身窗口或其控件的 F9。参数为本线程待分发的消息，返回真表示已消费。</summary>
        public bool PreFilterMessage(ref Message message)
        {
            // WM_KEYDOWN 的第 30 位记录按键先前是否已按下。主桌面按住再切入时不接收连发。
            const int keyDown = 0x0100;
            const long repeated = 1L << 30;
            if (message.Msg!=keyDown || message.WParam!=new IntPtr((int)Keys.F9) ||
                IsDisposed || !IsHandleCreated) return false;
            IntPtr viewer=Handle;
            if (message.HWnd!=viewer && !IsChild(viewer,message.HWnd)) return false;
            if (!leaveForLogoff && !preparing && !connecting && !firstAssistant && !firstBoot &&
                !InRun() && (gate==null || gate.Done)) return false;

            // 只在接入期间截住发给本窗口的 F9。失焦后才出队的旧按键不能转交控件或停止分身。
            if (Visible && WindowState!=FormWindowState.Minimized && GetForegroundWindow()==viewer &&
                (message.LParam.ToInt64() & repeated)==0)
                Cancel("分身窗口 F9");
            return true;
        }

        /// <summary>把设计坐标转为系统 DPI 的实际像素。视口尺寸单独按子会话比例计算。</summary>
        private int Px(int value) { return (int)Math.Round(value * scale); }

        /// <summary>创建支持中文系统字体、键盘导航和屏幕阅读器的静态文案。</summary>
        private Label Caption(Control parent, string text, float points, Color color, bool bold)
        {
            var label = new Label();
            label.UseMnemonic = false;
            label.Font = new Font("Microsoft YaHei UI",points,bold ? FontStyle.Bold : FontStyle.Regular);
            label.ForeColor = color;
            label.Text = text;
            label.TextAlign = ContentAlignment.MiddleLeft;
            label.BackColor = Color.Transparent;
            parent.Controls.Add(label);
            return label;
        }

        /// <summary>创建带明确操作名的按钮。暗色主按钮与浅色次按钮在禁用时仍可辨识。</summary>
        private Button ActionButton(Control parent, string name, bool accent, Action action)
        {
            var button = new Button();
            button.FlatStyle = FlatStyle.Flat;
            button.FlatAppearance.BorderSize = accent ? 0 : 1;
            button.FlatAppearance.BorderColor = Color.FromArgb(226,211,207);
            button.BackColor = accent ? Ribbon : Color.White;
            button.ForeColor = accent ? Color.White : Ink;
            button.Text = name;
            button.UseVisualStyleBackColor = false;
            button.Cursor = Cursors.Hand;
            button.Click += delegate { action(); };
            parent.Controls.Add(button);
            return button;
        }

        /// <summary>接收本轮工具页的按钮授权。仅一次性的一键启动能在配对后自动投递游戏请求。</summary>
        internal Viewer(Afu origin)
        {
            owner=origin;
            AutoScaleMode = AutoScaleMode.None;
            using (Graphics graphics = Graphics.FromHwnd(IntPtr.Zero)) scale = graphics.DpiX/96f;
            Font = new Font("Microsoft YaHei UI", 9.5f);
            Text = "后台桌面  ·  本机";
            StartPosition = FormStartPosition.CenterScreen;
            BackColor = Paper;
            DoubleBuffered = true;
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath) ?? SystemIcons.Application;
            var box = Screen.PrimaryScreen.WorkingArea.Size;
            MinimumSize = SizeFromClientSize(new Size(Px(770),Px(470)));
            ClientSize = new Size(Math.Min(Px(1080),Math.Max(Px(770),box.Width-Px(80))),
                Math.Min(Px(732),Math.Max(Px(470),box.Height-Px(80))));

            Controls.Add(home);
            home.BackColor = Paper;
            Controls.Add(monitor);
            monitor.Visible = false;
            monitor.BackColor = backdrop;
            title = Caption(this, "阿芙分身", 14, Ink, true);
            state = Caption(this, "本机控制台", 9.5f, Ribbon, true);
            hint = Caption(this, "", 9, Faded, false);
            hint.AutoEllipsis = true;
            divider.BackColor = Color.FromArgb(235,226,221);
            Controls.Add(divider);

            // 启动卡只显示本机技术条件，不显示用户名、路径、主机名或游戏账号。
            home.Controls.Add(card);
            card.BackColor = Color.White;
            card.Paint += DrawDiagram;
            subtitle = Caption(card,"打开第二个桌面",18,Ink,true);
            body = Caption(card,"在独立桌面中运行应用，主桌面继续工作。",10,Faded,false);
            identity = Caption(card,"",10,Ink,true);
            details = Caption(card,"",9,Faded,false);
            sizeText = Caption(card,"桌面分辨率",9,Faded,true);
            size.DropDownStyle = ComboBoxStyle.DropDownList;
            size.FlatStyle = FlatStyle.Flat;
            size.Font = new Font("Microsoft YaHei UI",10);
            size.AccessibleName = "独立桌面分辨率";
            foreach (int w in widths) size.Items.Add(w+" × "+(w*9/16));
            size.SelectedIndex = 0;
            card.Controls.Add(size);
            privacy = Caption(card,"仅本机连接   /   静音   /   不共享剪贴板",9,Ribbon,false);
            refresh = ActionButton(this,"刷新",false,delegate { RefreshInfo(""); });
            settings = ActionButton(card,"开启子会话",false,Change);
            connect = ActionButton(card,"连接桌面",true,delegate { PrepareSession(false,true); });
            behind = ActionButton(this,"放到后台",false,Behind);
            access = ActionButton(this,"打开阿芙",true,AccessOrFocus);
            disconnect = ActionButton(this,"断开",false,delegate { RequestExit(false); });
            // 注销与日常断开分开放置。只唤起主阿芙的确认窗，查看器不接收注销命令。
            logoff = ActionButton(this,"注销桌面",false,delegate {
                if (!CanAskLogoff()) return;
                owner.Mark(Afu.AskLogoff,true);
                hint.Text="请在主界面确认是否关闭分身中的所有程序。";
                ReturnToMain();
            });
            logoff.ForeColor = Color.FromArgb(164,49,44);

            // 托盘菜单不提供启动任务或远程命令。双击只返回查看器。
            menu.Items.Add("查看桌面",null,delegate { RestoreViewer(); });
            menu.Items.Add("手动接入阿芙",null,delegate { RestoreViewer(); Arm(false,false); });
            menu.Items.Add("断开并退出",null,delegate { RequestExit(true); });
            tray.Icon = Icon;
            tray.Text = "后台桌面 · 双击查看";
            tray.ContextMenuStrip = menu;
            tray.DoubleClick += delegate { RestoreViewer(); };

            // 每 150ms 刷新会话状态。窗口按键由消息循环即时处理，独立通信线程仍监督界面心跳。
            timer.Interval = 150;
            timer.Tick += delegate { RefreshGate(); };
            Resize += delegate { Arrange(); CheckMinimized(); };
            // 查看或操作游戏只撤回置底证明。保持远程控件原有焦点，分身内的 F9 仍单独处理。
            Activated += delegate { ForgetPark(); };
            Shown += delegate { BeginSession(); };
            FormClosing += ClosingView;
            ShowView(false);
            Arrange();
        }

        /// <summary>先启动按钮看护，再处理本次点击。空分身和完整启动使用相同的系统检查。</summary>
        private void BeginSession()
        {
            RefreshInfo("");
            Arrange();
            timer.Start();
            firstAssistant=owner.StartAssistant;
            PrepareSession(owner.StartGame,true);
        }

        /// <summary>合并展示本次确实需要的系统操作，只在本人同意后执行。确认后再次检查，保护配置没变才继续。</summary>
        private async void PrepareSession(bool boot, bool connectAfter)
        {
            if (preparing || connecting || surface!=null || pendingExit || !owner.Alive) return;
            RefreshInfo("");
            if (!connect.Enabled)
            {
                if (connectAfter) owner.Record("子桌面未连接",false,!lastClean || cleanupFault);
                return;
            }
            bool unknown=info.PendingSwitch;
            bool enable=unknown || !info.Enabled;
            bool start=info.Status==ServiceControllerStatus.Stopped;
            uint expected=info.Child;
            preparing=true;
            int serial=++preparation;
            cancelled=false;
            refresh.Enabled=connect.Enabled=settings.Enabled=size.Enabled=false;
            string feedback="";
            bool ready=false;
            try
            {
                if (start && !LocalService.SafeToStart())
                {
                    feedback="保留现有网络或服务配置。请本人核实系统的远程桌面服务，程序未启动它。";
                    return;
                }
                if (enable || start)
                {
                    string message="此次打开分身需要你确认以下操作。\n\n";
                    if (enable) message+="• 核实 Windows 本地子会话，未开启时启用。开关会保留到手动关闭。\n";
                    if (start) message+="• 请求启动系统远程桌面服务。保留原启动方式，退出后不强停共用服务。\n";
                    message+="\n不更改网络远程登录、防火墙或登录策略。此步骤不保存密码。确定继续？";
                    if (MessageBox.Show(this,message,"阿芙 · 本机分身设置",MessageBoxButtons.YesNo,
                            MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)
                    { feedback="已取消，未更改设置。"; return; }
                }
                if (cancelled || !owner.Alive || owner.Take(Afu.Stop)) { feedback="已取消。"; return; }
                if (info.Status!=ServiceControllerStatus.Running)
                {
                    hint.Text="正在等待本机远程桌面服务，在分身窗口按 F9 可取消后续操作。";
                    // 本机服务控制器调用没有界面依赖。服务管理器即使阻塞，也不能拖住停止和退出。
                    Task<bool> attempt=Task.Run(delegate {
                        return LocalService.Ready(start,delegate { return cancelled || serial!=preparation; });
                    });
                    Task finished=await Task.WhenAny(attempt,Task.Delay(15000));
                    if (finished!=attempt || !(await attempt))
                    {
                        cancelled=true;
                        feedback="未确认本机服务已运行，请核对系统状态。未连接桌面。";
                        return;
                    }
                }
                if (IsDisposed || cancelled || pendingExit || !owner.Alive || owner.Take(Afu.Stop))
                { feedback="本次连接已取消。"; return; }
                var current=EnvironmentInfo.Read();
                if (current.Problem!=null || current.PendingSwitch || current.PendingChild ||
                    current.Child!=expected || current.Status!=ServiceControllerStatus.Running ||
                    !Sessions.Interactive() || (!unknown && current.Enabled==enable))
                { feedback="系统状态有变化，未继续。"; return; }
                if (enable && !current.Enabled && Program.ChangeSwitch(true,true)!=0)
                { feedback="未开启本地子会话，请核对系统提示。"; return; }
                ready=true;
            }
            catch (Exception ex)
            {
                feedback="准备本机组件失败，系统错误 0x"+ex.GetBaseException().HResult.ToString("X8")+"。";
            }
            finally
            {
                preparing=false;
                if (!IsDisposed) RefreshInfo(feedback);
                // 用户取消系统确认、准备失败都要撤销主端这一次请求，不在后台留一份等待新连接的任务。
                if (!IsDisposed && connectAfter && !ready && !pendingExit)
                    owner.Record("连接未完成",false,!lastClean || cleanupFault);
            }
            if (ready && connectAfter && !cancelled && !IsDisposed && owner.Alive && !pendingExit &&
                connect.Enabled && expected==info.Child && !owner.Take(Afu.Stop))
            {
                firstBoot=boot;
                connecting=true;
                try { Connect(); }
                finally
                {
                    connecting=false;
                    if (surface==null && !IsDisposed)
                    {
                        firstBoot=false;
                        owner.Record("连接未完成",false,!lastClean || cleanupFault);
                    }
                }
            }
            else if (connectAfter && !IsDisposed && !pendingExit)
                owner.Record("连接未完成",false,!lastClean || cleanupFault);
        }

        /// <summary>绘制两块相叠的屏幕，按卡片实际宽度决定是否留出图示空间。</summary>
        private void DrawDiagram(object sender, PaintEventArgs e)
        {
            int x = card.ClientSize.Width-Px(228), y = Px(34);
            if (x<Px(452)) return;
            Graphics g=e.Graphics;
            g.SmoothingMode=SmoothingMode.AntiAlias;
            using (var pen=new Pen(Ribbon,Math.Max(2,Px(2))))
            using (var bg=new SolidBrush(Color.FromArgb(251,227,213)))
            using (var flower=new SolidBrush(Ribbon))
            using (var dark=new SolidBrush(Ink))
            {
                g.FillRectangle(bg,x+Px(14),y,Px(153),Px(91));
                g.DrawRectangle(pen,x+Px(14),y,Px(153),Px(91));
                g.FillRectangle(dark,x+Px(43),y+Px(32),Px(151),Px(90));
                g.FillRectangle(Brushes.White,x+Px(51),y+Px(47),Px(135),Px(67));
                g.FillRectangle(bg,x+Px(61),y+Px(56),Px(61),Px(48));
                // 四瓣花来自阿芙侧边发饰，只绘在尚未连接时的示意图里，不叠到分身画面上。
                foreach (Point offset in new[]{new Point(0,-8),new Point(8,0),new Point(0,8),new Point(-8,0)})
                    g.FillEllipse(flower,x+Px(84+offset.X),y+Px(73+offset.Y),Px(14),Px(14));
                g.FillEllipse(Brushes.White,x+Px(88),y+Px(77),Px(6),Px(6));
                for (int i=0;i<3;i++)
                    g.DrawLine(pen,x+Px(132),y+Px(64+i*15),x+Px(173-i*6),y+Px(64+i*15));
            }
        }

        /// <summary>按设备像素调整布局。缩放外框不修改分身分辨率，避免游戏运行中坐标漂移。</summary>
        private void Arrange()
        {
            if (title == null || logoff == null || WindowState == FormWindowState.Minimized) return;
            int w=ClientSize.Width,h=ClientSize.Height;
            title.SetBounds(Px(21),0,Px(112),Px(62));
            state.SetBounds(Px(141),0,w-Px(452),Px(62));
            refresh.SetBounds(w-Px(106),Px(13),Px(84),Px(36));
            disconnect.SetBounds(w-Px(92),Px(13),Px(70),Px(36));
            // 撤下独立停止按钮后，任务停止统一使用分身 F9 或主页停止。
            access.SetBounds(w-Px(300),Px(13),Px(96),Px(36));
            behind.SetBounds(w-Px(196),Px(13),Px(96),Px(36));
            divider.SetBounds(0,Px(61),w,1);
            // 底栏为 45 个逻辑像素，右侧保留按钮和原有页边距，游戏视口尺寸不变。
            hint.SetBounds(Px(21),h-Px(45),w-Px(logoff.Visible ? 150 : 42),Px(45));
            logoff.SetBounds(w-Px(117),h-Px(39),Px(96),Px(32));
            home.SetBounds(0,Px(62),w,h-Px(107));
            monitor.Bounds=home.Bounds;
            int cw=Math.Min(Px(812),w-Px(50)),ch=Math.Min(Px(378),home.Height-Px(20));
            card.SetBounds((w-cw)/2,(home.Height-ch)/2,cw,ch);
            int left=Px(32);
            subtitle.SetBounds(left,Px(21),Px(410),Px(44));
            body.SetBounds(left,Px(69),Px(409),Px(32));
            identity.SetBounds(left,Px(119),Px(410),Px(27));
            details.SetBounds(left,Px(148),cw-2*left,Px(29));
            sizeText.SetBounds(left,Px(190),Px(98),Px(30));
            size.SetBounds(left+Px(103),Px(190),Px(171),Px(30));
            privacy.SetBounds(left,Px(229),cw-2*left,Px(28));
            settings.SetBounds(cw-left-Px(281),ch-Px(62),Px(132),Px(40));
            connect.SetBounds(cw-left-Px(137),ch-Px(62),Px(137),Px(40));
            card.Invalidate();
            if (surface == null || surface.IsDisposed || monitor.Height <= 0) return;
            int a=surface.SessionWidth>0 ? surface.SessionWidth : requestedWidth;
            int b=surface.SessionHeight>0 ? surface.SessionHeight : requestedHeight;
            if (a<=0 || b<=0) return;
            int vw=Math.Min(monitor.Width,monitor.Height*a/b),vh=vw*b/a;
            surface.SetBounds((monitor.Width-vw)/2,(monitor.Height-vh)/2,vw,vh);
        }

        /// <summary>在首页与连接页之间切换；关闭查看器时撤下托盘入口，防止多次连接累积图标。</summary>
        private void ShowView(bool live)
        {
            shownFocus=0;
            access.Text="打开阿芙";
            monitor.Visible = tray.Visible = behind.Visible = disconnect.Visible = live;
            logoff.Visible=live;
            logoff.Enabled=false;
            Arrange();
            access.Visible=false;
            refresh.Visible = home.Visible = !live;
            access.Enabled = behind.Enabled = false;
            disconnect.Enabled = true;
            if (!live) Text = "后台桌面  ·  本机";
        }

        /// <summary>重新读取系统状态；仅在主进程不繁忙且目标已确认时允许连接和更改。</summary>
        private void RefreshInfo(string feedback)
        {
            info = EnvironmentInfo.Read();
            bool clear = info.Problem == null && info.Admin;
            state.Text = info.Problem!=null ? "需检查" : info.PendingSwitch || info.PendingChild ? "服务启动后核实" :
                info.Enabled ? "本地子会话已开启" : "本地子会话未开启";
            identity.Text = info.Os;
            details.Text = (info.Component ?? "控件不可用") + "   ·   服务启动方式 " + info.Service;
            settings.Text = info.Enabled ? "关闭子会话功能" : "开启子会话功能";
            settings.Enabled = clear && !info.PendingSwitch && !info.PendingChild && info.Child == Sessions.None;
            connect.Text = info.Child == Sessions.None ? "连接桌面" : "重新连接";
            connect.Enabled = clear && (info.Child == Sessions.None || info.Enabled && info.ChildState == 4);
            // 在本窗口点过「断开」后仍然可以注销原分身，无需再连接或重新输入密码。
            if (surface==null)
            {
                logoff.Visible=clear && info.Child!=Sessions.None && info.ChildState==4;
                logoff.Enabled=CanAskLogoff();
                Arrange();
            }
            size.Enabled = clear && info.Child == Sessions.None;
            refresh.Enabled = true;
            string why = info.Hint;
            if (info.IsHome) why = "家庭版兼容性未确认。"+why;
            hint.Text = feedback.Length == 0 ? why : feedback+"  "+why;
        }

        /// <summary>在已回到首页时补读刚断开的子会话。由主端确认注销时，即使定时补读已结束也做一次现场核对。</summary>
        private void CheckDetached(bool confirmed)
        {
            if (detachedCandidate==Sessions.None || surface!=null || paired || gate!=null ||
                preparing || connecting || ending || pendingExit || !owner.Alive) return;
            // 绝不把新编号代入先前的断开结果。主端还会复核确认前后的登录时间、本人身份和会话号。
            if (info!=null && info.Child!=Sessions.None && info.Child!=detachedCandidate)
            {
                detachedCandidate=Sessions.None;
                return;
            }
            if (info!=null && info.Child==detachedCandidate && info.ChildState==4 && info.Problem==null)
            {
                detachedCandidate=Sessions.None;
                return;
            }
            long now=Sessions.GetTickCount64();
            if (!confirmed && (now<detachNext || now>=detachUntil)) return;
            detachNext=now+DetachSampleMs;
            // 等候时仅查本机父子关系、连接状态和用户。确认真的断开后才更新界面，不主动重连、投递任务或注销。
            if (Sessions.CanResume(detachedCandidate)) RefreshInfo(result);
        }

        /// <summary>用户点设置后重新读取真实值。已有子会话时不允许修改系统开关。</summary>
        private void Change()
        {
            bool old = info.Enabled;
            RefreshInfo("");
            if (!settings.Enabled || old != info.Enabled) return;
            if (!old) { PrepareSession(false,false); return; }
            int code=Program.ChangeSwitch(false);
            RefreshInfo(code==0 ? "已回读开关。" : code==8 ? "已取消。" : "开关未确认，返回码 "+code+"。");
        }

        /// <summary>核对目标后新建本机 ActiveX。只允许用户同意的重连，发现已有活动查看器直接退出。</summary>
        private void Connect()
        {
            uint expected=info.Child;
            RefreshInfo("");
            if (!connect.Enabled || expected != info.Child) return;
            if (!info.Admin || !owner.Alive || !info.Enabled || info.Status!=ServiceControllerStatus.Running) return;
            if (expected != Sessions.None && !owner.TakeResume(expected) &&
                !(Sessions.CanResume(expected) && TwinLogin.Saved()) && MessageBox.Show(this,
                "Windows 中已有断开的子会话。\n只有确认属于你要恢复的工作时才重新连接。不会恢复上次的任务许可。",
                "确认重连",MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2) != DialogResult.Yes) return;
            if (IsDisposed || pendingExit || cancelled || !owner.Alive || owner.Take(Afu.Stop)) return;
            if (!Sessions.Interactive()) { hint.Text="主桌面不可交互，请检查锁屏或系统确认窗口。"; return; }
            requestedWidth = widths[size.SelectedIndex];
            requestedHeight = requestedWidth*9/16;
            reconnectId = expected;
            // 只有开始新连接才丢弃旧连接的补读对象，避免在新分身中继续更新旧窗。
            detachedCandidate=Sessions.None;
            paired = minimized = executing = false;
            child = Sessions.None;
            gate = null;
            ShowView(true);
            state.Text = "正在连接";
            hint.Text = "正在登录本机分身。若 Windows 要求验证，请在系统窗口中完成。";
            try
            {
                surface = new Surface(info.Clsid);
                ((ISupportInitialize)surface).BeginInit();
                monitor.Controls.Add(surface);
                Arrange();
                ((ISupportInitialize)surface).EndInit();
                surface.Prepare(requestedWidth,requestedHeight);
                // 控件初始化可能耗时。Connect 前重新确认目标没有被其他查看器占用。
                var fresh = EnvironmentInfo.Read();
                if (!fresh.Enabled || fresh.Problem!=null || expected != fresh.Child ||
                    (expected!=Sessions.None && fresh.ChildState!=4) || !Sessions.Interactive())
                { Finish("系统状态有变化，已取消连接。"); return; }
                started = Sessions.GetTickCount64();
                surface.Start();
            }
            catch (Exception ex)
            {
                string step = surface == null ? "创建控件" : surface.Step;
                Finish(step + "失败，错误 0x" + ex.HResult.ToString("X8") + "。");
            }
        }

        /// <summary>每次绑定前复查连接、实际会话号及输入桌面。窗口滚动状态不会参与身份推断。</summary>
        private bool Valid()
        {
            return surface!=null && paired && surface.Connected() && child!=Sessions.None &&
                   Sessions.Paired(child) && Sessions.Interactive() && WindowState!=FormWindowState.Minimized;
        }

        /// <summary>分身整单状态覆盖执行段间隙，主页只在交单期间提供提示。均不能授予输入权限。</summary>
        private bool InRun()
        {
            return firstBoot || executing || (gate!=null && !gate.Done && (gate.ChildBusy || gate.Wanted!=0 || gate.StartingGame)) ||
                   (owner!=null && owner.Alive && owner.Take(Afu.HostRunning));
        }

        /// <summary>确认本轮仍使用原来的远程控件。用户输入由该控件直接传给分身，不禁用也不补发点击。</summary>
        private bool LiveSurface()
        {
            return surface!=null && surface.IsHandleCreated && surface.Parent==monitor &&
                   !surface.IsDisposed && IsWindowEnabled(surface.Handle);
        }

        /// <summary>接入前可启动阿芙。执行中仅确认当前切回请求，不改变输入焦点或重开任务。</summary>
        private void AccessOrFocus()
        {
            // 按钮只向同一分身请求显示。即使主页在线，仍由同一个执行器接单，绝不再开一份。
            if (shownFocus==0)
            {
                if (gate==null) Arm(true,false,true);
                else if (gate.Granted && gate.DeliveryDone && !gate.Done && gate.Reason==null)
                    gate.ShowAssistant();
                return;
            }
            if (gate==null || shownFocus==0 || !executing || ending || minimized ||
                !LiveSurface() || GetForegroundWindow()!=Handle) return;
            gate.ConfirmFocus(shownFocus);
            access.Enabled=false;
        }

        /// <summary>按明确选择投递一次阿芙或等待手动启动。重新接入默认只开助手，不重放上次的游戏请求。</summary>
        private void Arm(bool deliver, bool launchGame, bool local=false, uint directPid=0)
        {
            // 尚未由界面消费的上一轮回执也视作占用，避免快速双击覆盖释放结果。
            if (!paired || ending || gate!=null || !Valid() || cleanupFault || (!local && !owner.Alive)) return;
            if (local && (launchGame || (!deliver && directPid==0) || (!lastClean && !owner.Alive))) return;
            if (directPid!=0 && (!local || deliver || !lastClean || InRun())) return;
            if (owner.Take(Afu.Report))
            {
                // 此时只有本人在没有主页的空闲分身上再次点击才可确认上一轮的正常释放。
                if (owner.Alive || !local || owner.Take(Afu.Unsafe)) return;
                owner.Mark(Afu.Report,false);
            }
            if (!lastClean)
            {
                if (MessageBox.Show(this,"上一个客户端没有发回释放回执。请在子桌面核对执行器已停、按键已松开。\n已核实并开放一次新接入？",
                    "核对上一轮",MessageBoxButtons.YesNo,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2)!=DialogResult.Yes)
                    return;
                lastClean = true;
            }
            if (!Valid()) { hint.Text="桌面状态变化，未开放接入。"; return; }
            access.Enabled=false;
            lastAttention=false;
            Text="后台桌面  ·  子会话 "+child;
            // 只有本轮重新取得接入许可才能解除上一轮停止。显示、置底、恢复窗口均不解除。
            cancelled=false;
            surfaceMisses=0;
            nextSurfaceCheck=0;
            activeSurface=surface.Handle;
            // 捕获原有窗口句柄。通信线程只用 Win32 查询它们，不触碰跨线程的 WinForms 或远程桌面控件。
            IntPtr frame=Handle, container=monitor.Handle, content=activeSurface;
            uint expected;
            uint uiThread=GetWindowThreadProcessId(frame,out expected);
            gate=new TaskGate(owner,child,deliver,launchGame,RequestReview,delegate {
                uint actual;
                return uiThread!=0 && GetWindowThreadProcessId(frame,out actual)==uiThread && actual==expected &&
                       GetWindowThreadProcessId(content,out actual)==uiThread && actual==expected &&
                       IsChild(frame,container) && IsChild(container,content) && IsWindowEnabled(content) &&
                       IsWindowEnabled(frame) && IsWindowVisible(content) && !IsIconic(frame) && GetForegroundWindow()!=frame;
            },directPid);
            // 手动接入者打开的也是完整界面。由主端发任务时后台启动，不额外弹窗挡住游戏。
            if (local || !deliver) gate.ShowAssistant();
        }

        /// <summary>只撤销协作程序的运行许可，不杀进程，也不向游戏或其他桌面模拟按键。</summary>
        private void Cancel(string reason)
        {
            // 主界面停止、分身 F9 或系统中断使本次证明失效，不能沿用普通退出成功的状态。
            if (reason!="查看连接结束") leaveForLogoff=false;
            cancelled=true;
            // 先撤销未完成的自动置底。停止之后不能再替本人切换焦点。
            parkTries=parkStable=0;
            owner.Mark(Afu.ParkRun,false);
            firstAssistant=false;
            if (firstBoot) { firstBoot=false; hint.Text=reason+"，已取消一键启动。"; }
            if (gate != null)
            {
                if (!gate.Done) gate.Stop(reason);
            }
            else if (!pendingExit && (preparing || connecting || surface!=null ||
                     reason=="主界面请求停止" || reason=="主端撤销请求"))
                owner.Record(reason,false,!lastClean || cleanupFault);
        }

        /// <summary>激活或查看即终止本轮置底证明。此后手动置底只更新当前位置。</summary>
        private void ForgetPark()
        {
            parkTries=parkStable=0;
            placedBehind=false;
            owner.Mark(Afu.ParkRun,false);
            owner.Mark(Afu.Parked,false);
        }

        /// <summary>仅当查看器自己持有焦点时，尝试还给同包主阿芙。本人正在用其它窗口时不切焦点。</summary>
        private void ReturnToMain()
        {
            if (GetForegroundWindow()!=Handle) return;
            IntPtr target=owner.MainWindow();
            uint pid;
            if (target!=IntPtr.Zero && !IsIconic(target) && IsWindowEnabled(target) &&
                GetWindowThreadProcessId(target,out pid)!=0 && pid==(uint)owner.MainPid &&
                owner.Alive && GetForegroundWindow()==Handle)
                SetForegroundWindow(target);
        }

        /// <summary>核查本窗下面是否还有可见普通应用。层次变化、未知句柄或过多窗口均不签发证明。</summary>
        private bool BehindApplications()
        {
            // GW_HWNDLAST=1，GW_HWNDNEXT=2。通常直接到末窗。桌面壳与隐藏窗可能排在查看器之后。
            // 只向后看最多 64 层，核实首尾一致，不枚举标题、不保存其他进程的信息。
            IntPtr last=GetWindow(Handle,1), current=Handle;
            if (last==IntPtr.Zero || !Visible || IsIconic(Handle)) return false;
            for (int i=0;i<64;i++)
            {
                if (current==last) return GetWindow(Handle,1)==last;
                IntPtr next=GetWindow(current,2);
                if (next==IntPtr.Zero || next==current || next==Handle) return false;
                current=next;
                if (!IsWindowVisible(current) || IsIconic(current)) continue;
                // 仅排除 Windows 桌面本身的两种容器。其他可见窗口即使未激活也使证明失效。
                var name=new StringBuilder(64);
                if (GetClassName(current,name,name.Capacity)==0 ||
                    (name.ToString()!="Progman" && name.ToString()!="WorkerW")) return false;
            }
            return false;
        }

        /// <summary>只读复核执行端仍有本次许可。自动放置不得跨越取消、退出、最小化及新一轮接入。</summary>
        private bool CanPark()
        {
            return !cancelled && !pendingExit && !ending && !minimized && paired && !cleanupFault &&
                   gate!=null && !gate.Done && gate.Reason==null && gate.Granted && gate.DeliveryDone;
        }

        /// <summary>后台沿用静音、非最小化、置底方案，不更改其他窗口的位置和音量。</summary>
        private void Behind()
        {
            placedBehind=false;
            if (!paired || ending || pendingExit || WindowState==FormWindowState.Minimized) return;
            ReturnToMain();
            // HWND_BOTTOM=1，保留大小和位置，不激活、不改宿主以外的窗口。
            if (!SetWindowPos(Handle,new IntPtr(1),0,0,0,0,0x0001|0x0002|0x0010))
                hint.Text="置底失败，Windows 错误 "+Marshal.GetLastWin32Error()+"。";
            else placedBehind=true;
        }

        /// <summary>只响应主页本次查看或托盘操作。主页点击之后若已切到其他应用，不再把焦点抢回来。</summary>
        private void RestoreViewer(bool fromHome=false)
        {
            ForgetPark();
            if (pendingExit || ending || !IsHandleCreated || !IsWindowEnabled(Handle)) return;
            IntPtr before=GetForegroundWindow();
            if (fromHome && before!=Handle)
            {
                uint source;
                if (before==IntPtr.Zero || GetWindowThreadProcessId(before,out source)==0 ||
                    source==0 || source!=(uint)owner.MainPid) return;
            }
            // 仅在真正最小化时用 SW_RESTORE=9。正常和最大化状态都不改大小、坐标或永久置顶属性。
            if (IsIconic(Handle)) ShowWindow(Handle,9);
            if (fromHome && GetForegroundWindow()!=before && GetForegroundWindow()!=Handle) return;
            // HWND_TOP=0，SWP_NOSIZE | NOMOVE | SHOWWINDOW。由收到本次点击的主页授予前台资格。
            if (GetForegroundWindow()!=Handle)
            {
                SetWindowPos(Handle,IntPtr.Zero,0,0,0,0,0x0001|0x0002|0x0040);
                if (GetForegroundWindow()==before) SetForegroundWindow(Handle);
            }
            if (GetForegroundWindow()!=Handle || IsIconic(Handle))
            {
                hint.Text="窗口仍在后台，请从任务栏打开「后台桌面」。";
                return;
            }
            // 已在前台才交还原远程控件的键盘焦点。F9 仍由原窗口的消息过滤器优先处理。
            if (paired && LiveSurface() && surface.CanFocus && !surface.ContainsFocus) surface.Focus();
        }

        /// <summary>识别当前查看器的最小化命令，已连通时改用放到后台，保持远程画面刷新。</summary>
        protected override void WndProc(ref Message message)
        {
            // WM_SYSCOMMAND 的低四位由 Windows 保留，SC_MINIMIZE 对应 0xF020。
            if (message.Msg==0x0112 && (message.WParam.ToInt64() & 0xFFF0)==0xF020 &&
                paired && !ending && !pendingExit && !minimized)
            {
                Behind();
                return;
            }
            base.WndProc(ref message);
        }

        /// <summary>系统直接缩小窗口而未投递菜单命令时，本次尺寸变化只排一次恢复，避免递归。</summary>
        private void CheckMinimized()
        {
            minimized=WindowState==FormWindowState.Minimized;
            if (!minimized) return;
            ForgetPark();
            if (!paired || ending || pendingExit || restoreQueued || !IsHandleCreated) return;
            restoreQueued=true;
            Surface expected=surface;
            BeginInvoke((MethodInvoker)delegate {
                try
                {
                    if (IsDisposed || !IsHandleCreated || !paired || surface!=expected || ending ||
                        pendingExit || WindowState!=FormWindowState.Minimized) return;
                    // SW_SHOWNOACTIVATE=4 恢复本窗但不抢焦点。只对当前已连接的同一个查看器置底。
                    ShowWindow(Handle,4);
                    minimized=WindowState==FormWindowState.Minimized;
                    if (!minimized) Behind();
                }
                finally { restoreQueued=false; }
            });
        }

        /// <summary>主端只回传阶段，不传游戏截图、账号、用户名和路径。子端停机后保留未确认告警。</summary>
        private void Publish()
        {
            bool live=gate!=null && !gate.Done && gate.Reason==null;
            logoff.Enabled=CanAskLogoff();
            disconnect.Enabled=!ending && !pendingExit && !InRun();
            owner.Mark(Afu.Linked,paired && !ending);
            owner.Mark(Afu.Online,live && gate.Granted && gate.DeliveryDone);
            owner.Mark(Afu.Joining,gate!=null && !gate.Done);
            owner.Mark(Afu.Reconnect,!paired && surface==null && !pendingExit && !ending &&
                       !preparing && !connecting && !minimized && !cleanupFault && lastClean);
            // 只在本单预备阶段置位。后续任一刷新发现失效，都锁存到下一次新请求。
            IntPtr foreground=GetForegroundWindow();
            bool parked=placedBehind && paired && !ending && !minimized && !pendingExit &&
                        foreground!=IntPtr.Zero && foreground!=Handle && BehindApplications();
            owner.Mark(Afu.Parked,parked);
            if (!parked || !live) owner.Mark(Afu.ParkRun,false);
            if (parkTries>0 || parkStable>0)
            {
                if (!CanPark()) parkTries=parkStable=0;
                else if (!parked)
                {
                    // 尝试未生效，或刚成功又被改变。连续计数归零，剩余放置次数只减不增。
                    parkStable=0;
                    if (parkTries>0) --parkTries;
                }
                else if (++parkStable>=ParkSamples)
                {
                    parkTries=parkStable=0;
                    owner.Mark(Afu.ParkRun,true);
                }
            }
            owner.Mark(Afu.LoginPending,surface!=null && !paired && !ending &&
                (surface.LoginNotice!=null || started!=0 && Sessions.GetTickCount64()-started>12000));
            owner.Mark(Afu.Available,paired && gate==null && lastClean && !cleanupFault &&
                       !pendingExit && !ending && !minimized && !executing && access.Enabled);
            owner.Mark(Afu.Busy,live && (gate.ChildBusy || gate.Wanted!=0 || gate.StartingGame));
            owner.Mark(Afu.Game,live && gate.GameReady);
            owner.Mark(Afu.Frame,live && gate.FrameReady);
            owner.Mark(Afu.Attention,lastAttention || (live && gate.AttentionNeeded) || surface==null);
            owner.Mark(Afu.Unsafe,!lastClean || cleanupFault);
        }

        private int reviewQueued;
        private bool refreshing;

        /// <summary>只排入一次原控件复核。积压的回调不能替换当前控制器，也不能跳过正常的身份检查。</summary>
        private void RequestReview(TaskGate source)
        {
            if (System.Threading.Interlocked.Exchange(ref reviewQueued,1)!=0) return;
            try
            {
                BeginInvoke((MethodInvoker)delegate {
                    System.Threading.Interlocked.Exchange(ref reviewQueued,0);
                    if (source==gate && !source.Done && source.Reason==null) RefreshGate();
                });
            }
            catch (InvalidOperationException) { source.Stop("查看器即将退出"); }
        }

        /// <summary>普通时钟和主动复核共用同一轮检查，避免弹窗消息循环重入同一个接入动作。</summary>
        private void RefreshGate()
        {
            if (refreshing || IsDisposed || Disposing) return;
            refreshing=true;
            try { Poll(); }
            finally { refreshing=false; }
        }

        /// <summary>轮询独立查看器。主页退出后继续维护连接、停止通道和本次子桌面。</summary>
        private void Poll()
        {
            // 关闭主页只解除按钮归属。查看器、已接入的子端、游戏与当前任务继续独立运行。
            if (owner.Take(Afu.Exit)) { pendingExit=true; leaveForLogoff=false; }
            // 同一轮同时收到停止和启动时，先消费旧请求，绝不在停止后再投递。
            bool attach=owner.Take(Afu.Attach);
            uint direct=owner.TakeDirect(child);
            bool abort=owner.Take(Afu.Abort);
            bool stopNow=owner.Take(Afu.Stop) || (gate!=null && gate.TakeStop());
            bool leave=owner.Take(Afu.LeaveForLogoff);
            if (owner.Take(Afu.SwitchFront))
            {
                // 主端弹出切换确认后，分身可能已自己开局。以此刻的整单和执行段状态作最后否决。
                if (!owner.Alive || stopNow || abort || attach || leave || direct!=0 || ending ||
                    pendingExit || preparing || connecting || firstAssistant || InRun())
                    owner.Mark(Afu.SwitchDenied,true);
                else pendingExit=true;
            }
            // 之前的断开提示可能早于 Windows 的实际状态变化。刷新后仍要经过全部空闲、身份和同一目标检查。
            if (!stopNow && !abort && !attach && detachedCandidate!=Sessions.None) CheckDetached(leave);
            if (stopNow) Cancel("主界面请求停止");
            else if (abort) Cancel("主端撤销请求");
            else if (direct!=0 && !leave && !attach && !pendingExit && !ending && paired && gate==null &&
                     lastClean && !cleanupFault && !minimized && !InRun())
            {
                // 子端已自行运行，只建立原有许可通道。与停止、注销、主端投递冲突时不排队。
                Arm(false,false,true,direct);
            }
            else if (leave && !attach && CanAskLogoff() && !owner.Take(Afu.Report) && SameLogoffTarget())
            {
                leaveForLogoff=true;
                pendingExit=true;
            }
            else if (attach && !pendingExit && gate==null && lastClean && !cleanupFault &&
                     !executing && !minimized && !ending && !owner.Take(Afu.Report))
            {
                if (paired && access.Enabled) Arm(true,false);
                else if (surface==null && !preparing && !connecting) PrepareSession(true,true);
            }
            if (leave && !leaveForLogoff) owner.Mark(Afu.LeaveDenied,true);
            // 查看优先，不能让自动置底把本人刚调出的画面立即盖回去。
            bool prepare=owner.Take(Afu.PrepareBack);
            bool back=owner.Take(Afu.Back);
            if (owner.Take(Afu.Show)) RestoreViewer(true);
            else if (!pendingExit && !ending && !stopNow && !abort)
            {
                if (prepare && CanPark())
                {
                    owner.Mark(Afu.ParkRun,false);
                    parkStable=0;
                    parkTries=ParkSamples;
                }
                if (parkTries>0 && parkStable==0 && CanPark())
                {
                    // 放置和观察分开。首次成功后只看实际层次，没有新授权时不会反复把窗口推回去。
                    Behind();
                }
                else if (back) Behind();
            }
            Publish();
            if (pendingExit && !ending)
            {
                cancelled=true;
                if (surface==null)
                {
                    if (leaveForLogoff && gate==null && lastClean && !cleanupFault && owner.Alive)
                        owner.Mark(Afu.LeftForLogoff,true);
                    Close();
                    return;
                }
                BeginEnd("已要求断开分身。",true);
            }
            if (ending)
            {
                if (gate==null || gate.Done || (gate.DeliveryDone && Sessions.GetTickCount64()-started>5500))
                    Finish(result);
                else if (!gate.DeliveryDone) hint.Text="正在等系统收回临时启动记录，已撤销接入。";
                return;
            }
            if (surface==null || started==0) return;
            try
            {
                if (surface.Ended) { BeginEnd(surface.Disconnection(),false); return; }
                if (!paired)
                {
                    if (!surface.Connected())
                    {
                        if (surface.LoginNotice!=null) hint.Text=surface.LoginNotice;
                        else if (Sessions.GetTickCount64()-started>90000) hint.Text="仍在等待 Windows 登录。请检查验证窗口，或点击断开。";
                        return;
                    }
                    uint current;
                    if (Sessions.Child(out current)!=0 || current==Sessions.None || !Sessions.Paired(current))
                    { hint.Text="连接已建立，正在核对 Windows 子会话。"; return; }
                    // 有些版本仅报告传输连接，必须再取得登录完成事件或同会话 Windows Shell 的证据。
                    if (!surface.LoggedIn && !Sessions.HasShell(current))
                    { hint.Text=surface.LoginNotice ?? "等待 Windows 登录完成，请检查本人验证窗口。"; return; }
                    if (reconnectId!=Sessions.None && reconnectId!=current)
                    { BeginEnd("重连目标变化，已断开。",false); return; }
                    child=current;
                    paired=true;
                    behind.Enabled=true;
                    Text="后台桌面  ·  子会话 "+child;
                    Arrange();
                    if (firstBoot)
                    {
                        firstBoot=firstAssistant=false;
                        Arm(true,true);
                    }
                    else if (firstAssistant)
                    {
                        // 首页明确点「打开分身」才自动展开一次完整界面，绝不附带启动游戏或上次任务。
                        firstAssistant=false;
                        if (!cancelled) Arm(true,false,true);
                    }
                }
                if (!surface.Connected() || !Sessions.Paired(child))
                { BeginEnd("子会话已断开或身份变化。",false); return; }
                state.Text="会话 "+child+"   ·   "+surface.SessionWidth+" × "+surface.SessionHeight;
                if (gate!=null && !gate.Done)
                {
                    if (!Sessions.Interactive()) Cancel("桌面状态改变");
                    else if (gate.Requested && !gate.Granted && gate.Reason==null)
                    {
                        gate.Beat();
                        gate.Grant();
                    }
                    else if (gate.Granted && gate.Reason==null)
                    {
                        byte ticket=gate.Wanted;
                        // 仅确认当前会话和执行段。不能在这条路径里截获鼠标或把焦点挪给窗口按钮。
                        if (ticket!=0 && (surface.IsDisposed || !surface.IsHandleCreated ||
                            surface.Parent!=monitor || surface.Handle!=activeSurface)) Cancel("分身画面不可用");
                        else if (ticket!=0 && !LiveSurface())
                        {
                            // 不等待、不阻塞消息泵。只有仍是同一会话及同一窗口，才能在后续刷新时恢复确认。
                            gate.HoldSurface();
                            // 主动刷新与定时刷新可能同一毫秒抵达。只按实际 150 毫秒周期计次，不延长心跳许可。
                            long stamp=Sessions.GetTickCount64();
                            if (stamp>=nextSurfaceCheck)
                            {
                                nextSurfaceCheck=stamp+150;
                                if (++surfaceMisses>SurfaceRetries) Cancel("分身画面不可用");
                            }
                        }
                        else
                        {
                            surfaceMisses=0;
                            nextSurfaceCheck=0;
                            executing=ticket!=0;
                            gate.Confirm(ticket);
                            gate.Beat();
                        }
                    }
                    else gate.Beat();
                    // 只有已暂停的同一执行段才显示切回按钮。
                    shownFocus=executing && gate.Reason==null ? gate.FocusOffer : 0;
                    // 主页在线时仍可调出分身阿芙。显示请求不归还执行段，不构成新任务。
                    bool local=gate.Granted && gate.DeliveryDone && gate.Reason==null;
                    access.Text=shownFocus!=0 ? "切回游戏" : "打开阿芙";
                    access.Visible=access.Enabled=shownFocus!=0 || local;
                    hint.Text=(shownFocus!=0 ? "点「切回游戏」返回原窗口" : gate.Status)+
                        (owner.Alive ? "   ·   两边都可查看和停止，分身内 F9 急停" :
                                       "   ·   主页已关闭，分身独立运行   ·   分身内 F9 急停");
                    return;
                }
                if (gate!=null)
                {
                    lastClean = gate.Released;
                    lastAttention = !gate.Granted || !lastClean;
                    CheckCleanup();
                    // 将结束原因与当前状态分开，避免把上次的回执当作新的停止。
                    hint.Text="上次接入已结束 · "+gate.Reason+"。"+gate.Status+"。";
                    // 只有确认执行端已经释放，才给出手动重新选择的提示。绝不重投停止前的任务。
                    if (lastClean && !cleanupFault && gate.Granted)
                        hint.Text+="点「打开阿芙」可重新接入，旧任务不会重开。";
                    // 主界面在查看器被遮住时仍可看到首因及释放结果。未授权、未确认和正常结束互不代替。
                    Text="后台桌面  ·  子会话 "+child+"  ·  上次接入结束 · "+gate.Reason+"  ·  "+gate.Status;
                    owner.Record(gate.Reason,gate.Activated,!lastClean || cleanupFault);
                    gate=null;
                }
                else if (executing || (!access.Enabled && lastClean))
                    hint.Text=owner.Alive ? "点「打开阿芙」在分身操作，或直接从主页运行任务。" :
                                           "主页已关闭。点「打开阿芙」可在分身里选择任务。";
                executing=false;
                shownFocus=0;
                access.Text="打开阿芙";
                access.Enabled=(owner.Alive || lastClean) && !minimized && !cleanupFault;
                access.Visible=access.Enabled;
            }
            catch (Exception ex) { BeginEnd("会话检查失败，错误 0x"+ex.HResult.ToString("X8")+"。",false); }
        }

        /// <summary>未能收回启动记录时报告精确的本次编号，避免误操作别的系统任务。</summary>
        private void CheckCleanup()
        {
            if (gate==null || gate.CleanupFailure==null || cleanupFault) return;
            cleanupFault=true;
            owner.Mark(Afu.Unsafe,true);
            MessageBox.Show(this,"未能收回本次临时启动记录。请在任务计划程序核对这一个名称，其他记录请保留。\n"+
                gate.CleanupFailure,"阿芙 · 需要检查",MessageBoxButtons.OK,MessageBoxIcon.Warning);
        }

        /// <summary>只允许空闲时请求注销确认。执行中的普通关窗只将查看器放到后台。</summary>
        private bool CanAskLogoff()
        {
            bool detached=surface==null && gate==null && info!=null &&
                info.Problem==null && info.Child!=Sessions.None && info.ChildState==4;
            return owner.Alive && (paired || detached) && !preparing && !connecting && !ending && !pendingExit &&
                !minimized && !InRun() && lastClean && !cleanupFault && !firstBoot &&
                (gate==null || (!gate.Done && gate.Reason==null && gate.Granted && gate.DeliveryDone &&
                                gate.Wanted==0 && !gate.StartingGame));
        }

        /// <summary>在主端确认后再次查本人原子会话。连接变化或控件不可读时拒绝断开，不重试。</summary>
        private bool SameLogoffTarget()
        {
            try
            {
                return surface==null ? Sessions.CanResume(info.Child) :
                    (!surface.Ended && surface.Connected() && Sessions.Paired(child));
            }
            catch (Exception) { return false; }
        }

        /// <summary>连接中关闭或断开要提示子桌面的程序仍可能运行，不能把断开说成注销。</summary>
        private void RequestExit(bool quit)
        {
            if (ending) return;
            // 执行中关窗只置底。用户仍可用分身 F9 或主页停止，再决定是否断开。
            if (InRun()) { Behind(); return; }
            if (surface==null) { if (quit) Close(); return; }
            Surface requested = surface;
            // 确认窗可继续处理心跳。取消断开或确认期间刚有新任务时保留原接入。
            if (MessageBox.Show(this,"断开会保留分身里的游戏和其他程序。\n如需全部关闭，请取消后点右下角「注销桌面」。\n\n确定断开？",
                "断开本机子会话", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2)==DialogResult.Yes &&
                surface==requested && !ending && !InRun())
                BeginEnd("已断开，未注销子桌面。",quit);
        }

        /// <summary>退出前给客户端留出回执时间。不等待无法响应的第三方程序。</summary>
        private void BeginEnd(string message, bool quit)
        {
            if (ending) return;
            ending=true;
            exiting=quit;
            result=message;
            Cancel("查看连接结束");
            logoff.Enabled=access.Enabled=behind.Enabled=disconnect.Enabled=false;
            started=Sessions.GetTickCount64();
            hint.Text="正在关闭本轮接入。";
        }

        /// <summary>释放控件、清除旧编号并回到首页，未收到释放回执必须让用户知情。</summary>
        private void Finish(string message)
        {
            started=0;
            firstBoot=false;
            if (gate!=null) lastClean = gate.Released;
            CheckCleanup();
            ForgetPark();
            if (!exiting || gate!=null || !lastClean || cleanupFault)
                owner.Record(gate!=null ? gate.Reason : "子桌面未连接",gate!=null && gate.Activated,
                             !lastClean || cleanupFault);
            owner.Mark(Afu.Unsafe,!lastClean || cleanupFault);
            owner.Mark(Afu.Online,false);
            owner.Mark(Afu.Game,false);
            owner.Mark(Afu.Frame,false);
            owner.Mark(Afu.Busy,false);
            owner.Mark(Afu.Linked,false);
            // 必须是原请求的自然释放。没有执行端时也只接受刚才专门确认过的这一条退出路径。
            bool releasedForLogoff=exiting && leaveForLogoff && lastClean && !cleanupFault &&
                (gate==null || (gate.Activated && gate.Released && gate.NormalRelease && gate.Reason=="查看连接结束"));
            if (!lastClean) message+=" 未确认释放，请检查子端。";
            gate=null;
            var old=surface;
            surface=null;
            if (old!=null) old.Dispose();
            if (releasedForLogoff && leaveForLogoff && owner.Alive)
                owner.Mark(Afu.LeftForLogoff,true);
            // 普通断开而且已安全释放时才补读。退出窗口或用户未完成配对均不保留待核对编号。
            detachedCandidate=!exiting && paired && lastClean && !cleanupFault ? child : Sessions.None;
            detachNext=Sessions.GetTickCount64();
            detachUntil=detachNext+DetachWindowMs;
            child=Sessions.None;
            executing=paired=ending=false;
            ShowView(false);
            if (exiting)
            {
                if (!lastClean) MessageBox.Show(this,"没有收到子端释放回执。请检查子桌面中的执行器和按键状态。","退出前提醒");
                Close();
                return;
            }
            RefreshInfo(message);
        }

        /// <summary>处理窗口关闭及系统关机，避免在 Windows 注销时反复弹框。</summary>
        private void ClosingView(object sender, FormClosingEventArgs e)
        {
            if ((surface!=null || InRun()) && e.CloseReason==CloseReason.UserClosing)
            {
                e.Cancel=true;
                RequestExit(true);
            }
            else Cancel("查看器即将退出");
        }

        /// <summary>异常退出时优先通知客户端，随后由 Windows 关闭本进程所有管道句柄。</summary>
        internal void EmergencyClose()
        {
            Cancel("主窗口异常");
            timer.Stop();
            tray.Visible=false;
        }

        /// <summary>停止时钟并释放仅本进程持有的 UI 资源，不结束任何外部程序。</summary>
        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                Cancel("查看器已退出");
                timer.Dispose();
                tray.Dispose();
                menu.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
