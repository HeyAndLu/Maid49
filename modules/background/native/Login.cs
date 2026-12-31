using System;
using System.Drawing;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Windows.Forms;

namespace LocalDesk
{
    /// <summary>系统 mstscax 类型库的 IMsTscNonScriptable。只声明第一个只写属性，不暴露读出密码的方法。</summary>
    [ComImport, Guid("C1E6743A-41C1-4A74-832A-0DD06C1C7A0E"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    internal interface ILocalLogon
    {
        // 由类型库确认首个槽位接收 BSTR。调用者持有本次缓冲并在返回时立即清零。
        void put_ClearTextPassword(IntPtr password);
    }

    /// <summary>仅管理当前用户主动保存给阿芙本机子会话的一项通用凭据。没有目标名参数或枚举功能。</summary>
    internal static class TwinLogin
    {
        private const string Target="Maid49/DesktopTwin/localhost.v1";
        private const uint Generic=1, LocalMachine=2; // WinCred 通用类型，当前用户仅本机持久化。
        private const int Missing=1168, Cancelled=1223; // Win32 ERROR_NOT_FOUND、ERROR_CANCELLED。
        private const int Capacity=513; // 512 个 UTF-16 字符加尾零，超过则拒绝保存，不截断。

        // 与 Windows SDK CREDENTIALW 布局一致。密码从始至终只在专用非托管缓冲中。
        [StructLayout(LayoutKind.Sequential)]
        private struct Credential
        {
            internal uint Flags, Type;
            internal IntPtr Name, Comment;
            internal System.Runtime.InteropServices.ComTypes.FILETIME Written;
            internal uint Bytes;
            internal IntPtr Secret;
            internal uint Persist, Count;
            internal IntPtr Attributes, Alias, User;
        }

        // CREDUI_INFOW。父窗只为 Windows 确定对话框归属，文本不含账号、游戏或桌面信息。
        [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)]
        private struct Prompt
        {
            internal int Size;
            internal IntPtr Parent;
            internal string Message, Title;
            internal IntPtr Banner;
        }

        [DllImport("advapi32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true)]
        private static extern bool CredReadW(string name,uint type,uint flags,out IntPtr value);
        [DllImport("advapi32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true)]
        private static extern bool CredWriteW(ref Credential value,uint flags);
        [DllImport("advapi32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true)]
        private static extern bool CredDeleteW(string name,uint type,uint flags);
        [DllImport("advapi32.dll")] private static extern void CredFree(IntPtr value);
        [DllImport("credui.dll",CharSet=CharSet.Unicode,ExactSpelling=true)]
        private static extern int CredUIPromptForWindowsCredentialsW(ref Prompt info,uint error,ref uint package,
            IntPtr input,uint size,out IntPtr output,out uint bytes,IntPtr save,uint flags);
        [DllImport("credui.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true)]
        private static extern bool CredUnPackAuthenticationBufferW(uint flags,IntPtr blob,uint size,
            StringBuilder user,ref uint userSize,StringBuilder domain,ref uint domainSize,IntPtr secret,ref uint count);
        [DllImport("oleaut32.dll",ExactSpelling=true)]
        private static extern IntPtr SysAllocStringLen(IntPtr from,uint count);

        /// <summary>在交还系统内存之前按实际字节数清零。逐字节写非托管内存，不生成托管副本。</summary>
        private static void Erase(IntPtr buffer,uint length)
        {
            if (buffer!=IntPtr.Zero)
                for (int n=0;n<length;n++) Marshal.WriteByte(buffer,n,0);
        }

        /// <summary>只接受当前控制台本人，支持本地账号、当前域及映射为同一 SID 的微软账户别名。</summary>
        private static bool CurrentAccount(string account)
        {
            if (String.IsNullOrWhiteSpace(account) || account.Length>512 ||
                Sessions.Here!=Sessions.WTSGetActiveConsoleSessionId() || !Sessions.Elevated()) return false;
            int slash=account.IndexOf('\\');
            if (slash>=0)
            {
                string prefix=account.Substring(0,slash);
                if (slash==0 || slash==account.Length-1 || account.LastIndexOf('\\')!=slash ||
                    !(prefix=="." || String.Equals(prefix,Environment.MachineName,StringComparison.OrdinalIgnoreCase) ||
                      String.Equals(prefix,Environment.UserDomainName,StringComparison.OrdinalIgnoreCase) ||
                      String.Equals(prefix,"MicrosoftAccount",StringComparison.OrdinalIgnoreCase) ||
                      String.Equals(prefix,"AzureAD",StringComparison.OrdinalIgnoreCase))) return false;
                if (prefix==".") account=Environment.MachineName+account.Substring(slash);
            }
            try { return Sessions.User().Equals(new NTAccount(account).Translate(typeof(SecurityIdentifier))); }
            catch (IdentityNotMappedException) { return false; }
            catch (ArgumentException) { return false; }
            catch (SystemException) { return false; }
        }

        /// <summary>由当前用户点保存后仅调用一次系统凭据窗口。取消不覆盖上次保存，未主动选择不写入。</summary>
        internal static bool Edit(IntPtr parent)
        {
            if (!Sessions.Interactive()) throw new InvalidOperationException();
            var info=new Prompt { Size=Marshal.SizeOf(typeof(Prompt)),Parent=parent,
                Title="阿芙 · 保存分身登录",
                Message="输入当前 Windows 账户和密码（不是 PIN）。确认后保存在这台电脑，仅用于登录本机分身。" };
            uint package=0,bytes=0;
            IntPtr packed=IntPtr.Zero,pass=IntPtr.Zero;
            try
            {
                // CREDUIWIN_GENERIC=1。凭据窗口由 Windows 创建，不读取当前密码，也不预填其他保存条目。
                int code=CredUIPromptForWindowsCredentialsW(ref info,0,ref package,IntPtr.Zero,0,
                                                             out packed,out bytes,IntPtr.Zero,1);
                if (code==Cancelled) return false;
                if (code!=0 || bytes==0 || packed==IntPtr.Zero) throw new InvalidOperationException();
                uint a=Capacity,b=Capacity,n=Capacity;
                var user=new StringBuilder(Capacity);
                var domain=new StringBuilder(Capacity);
                pass=Marshal.AllocHGlobal(Capacity*2);
                Erase(pass,Capacity*2);
                if (!CredUnPackAuthenticationBufferW(0,packed,bytes,user,ref a,domain,ref b,pass,ref n))
                    throw new InvalidOperationException();
                string name=user.ToString().Trim();
                if (domain.Length>0 && name.IndexOf('\\')<0) name=domain.ToString()+"\\"+name;
                if (!CurrentAccount(name) || !Sessions.Interactive()) throw new ArgumentException();
                int chars=0;
                while (chars<Capacity && Marshal.ReadInt16(pass,chars*2)!=0) ++chars;
                if (chars==0 || chars>=Capacity) throw new ArgumentException();
                var item=new Credential { Type=Generic,Persist=LocalMachine,Bytes=(uint)(chars*2),Secret=pass };
                try
                {
                    item.Name=Marshal.StringToCoTaskMemUni(Target);
                    item.User=Marshal.StringToCoTaskMemUni(name);
                    if (!CredWriteW(ref item,0)) throw new InvalidOperationException();
                }
                finally
                {
                    Marshal.FreeCoTaskMem(item.Name);
                    Marshal.FreeCoTaskMem(item.User);
                }
                return true;
            }
            finally
            {
                if (pass!=IntPtr.Zero) { Erase(pass,Capacity*2); Marshal.FreeHGlobal(pass); }
                if (packed!=IntPtr.Zero) { Erase(packed,bytes); Marshal.FreeCoTaskMem(packed); }
            }
        }

        /// <summary>状态查询只报告是否存在。连接时仅把本项目自己的那一项交给已复核的系统控件。</summary>
        private static bool Use(IRdp8 client,object control)
        {
            IntPtr data;
            if (!CredReadW(Target,Generic,0,out data))
            {
                if (Marshal.GetLastWin32Error()==Missing) return false;
                throw new InvalidOperationException();
            }
            Credential item=new Credential();
            try
            {
                item=(Credential)Marshal.PtrToStructure(data,typeof(Credential));
                if (item.Type!=Generic || item.Persist!=LocalMachine || item.Name==IntPtr.Zero ||
                    !String.Equals(Marshal.PtrToStringUni(item.Name),Target,StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException();
                if (client==null) return true;
                string name=Marshal.PtrToStringUni(item.User);
                if (!CurrentAccount(name) || item.Secret==IntPtr.Zero || item.Bytes==0 ||
                    item.Bytes>=Capacity*2 || item.Bytes%2!=0 || !Sessions.Interactive() || client.Connected!=0)
                    throw new InvalidOperationException();
                // 这里只接受已锁定为本机子会话的系统 ActiveX 实例，不可指定服务器、账号或凭据名称。
                Surface.VerifyLocal(client,control);
                int split=name.IndexOf('\\');
                client.Domain=split<0 ? "" : name.Substring(0,split);
                client.UserName=split<0 ? name : name.Substring(split+1);
                Surface.VerifyLocal(client,control);
                IntPtr bstr=SysAllocStringLen(item.Secret,item.Bytes/2);
                if (bstr==IntPtr.Zero) throw new OutOfMemoryException();
                try { ((ILocalLogon)control).put_ClearTextPassword(bstr); }
                finally { Marshal.ZeroFreeBSTR(bstr); }
                return true;
            }
            finally
            {
                Erase(item.Secret,item.Bytes);
                CredFree(data);
            }
        }

        /// <summary>不回显账号、密码或路径，设置页只显示该项的存在状态。</summary>
        internal static bool Saved() { return Use(null,null); }

        /// <summary>每次主动连接只向本机子会话提交一次凭据。读取失败时不使用其他条目。</summary>
        internal static bool Apply(IRdp8 client,object control) { return Use(client,control); }

        /// <summary>只在本人确认后删除专用条目。不存在时保持未保存状态，不触及 Windows 账户本身。</summary>
        internal static void Remove()
        {
            if (!Sessions.Interactive() || (!CredDeleteW(Target,Generic,0) && Marshal.GetLastWin32Error()!=Missing))
                throw new InvalidOperationException();
        }
    }

    /// <summary>独立的本机自动登录设置。打开时不会建立连接，用户可以只看状态或直接离开。</summary>
    internal sealed class LoginOptions : Form
    {
        private readonly Label state;
        private readonly Button save,remove;
        private bool editing;
        // 设置窗只返回有无未确认的系统错误，不把操作内容交给主端。
        internal bool Unconfirmed { get; private set; }
        [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr window,int command);

        // HWND_TOP 仅将自己的设置窗提至普通窗口前面，不常驻置顶，不改动其他程序。
        [DllImport("user32.dll",SetLastError=true)]
        private static extern bool SetWindowPos(IntPtr window,IntPtr after,int x,int y,int width,int height,uint flags);

        /// <summary>按系统缩放构建登录选项。wake 只通知本人从主界面再次打开本窗，输入完全由 Windows 提供。</summary>
        internal LoginOptions(System.Threading.EventWaitHandle wake)
        {
            Text="阿芙 · 分身自动登录";
            AutoScaleMode=AutoScaleMode.Dpi;
            AutoScaleDimensions=new SizeF(96,96);
            Font=new Font("Microsoft YaHei UI",10);
            StartPosition=FormStartPosition.CenterScreen;
            FormBorderStyle=FormBorderStyle.FixedDialog;
            MinimizeBox=MaximizeBox=false;
            BackColor=Color.White;
            ClientSize=new Size(524,320);
            var title=new Label { Text="分身自动登录",Font=new Font(Font.FontFamily,15,FontStyle.Bold),
                ForeColor=Color.FromArgb(33,39,52),Bounds=new Rectangle(24,21,470,39) };
            state=new Label { Bounds=new Rectangle(24,67,476,44),ForeColor=Color.FromArgb(14,100,85) };
            var about=new Label { Bounds=new Rectangle(24,116,476,120),ForeColor=Color.FromArgb(68,76,88),
                Text="保存后，下次展开本机分身会使用此电脑当前 Windows 账户的密码。微软账户可填写系统登录框里的完整账户名。请勿输入 PIN 或游戏密码。\r\n\r\n密码保存在本机 Windows 凭据管理器中。用同一 Windows 账户运行的其他程序也可能读取它。仅在自己的电脑上开启。" };
            save=new Button { Text="保存密码",Bounds=new Rectangle(24,252,136,41),FlatStyle=FlatStyle.Flat,
                ForeColor=Color.White,BackColor=Color.FromArgb(161,60,84) };
            remove=new Button { Text="删除已保存的密码",Bounds=new Rectangle(171,252,166,41) };
            var cancel=new Button { Text="关闭",Bounds=new Rectangle(394,252,106,41),DialogResult=DialogResult.Cancel };
            save.Click+=delegate { Change(false); };
            remove.Click+=delegate { Change(true); };
            cancel.Click+=delegate { Close(); };
            Controls.AddRange(new Control[] { title,state,about,save,remove,cancel });
            CancelButton=cancel;
            Shown+=delegate { ReadState(); };
            // 只在本人打开设置的期间处理再次显示的事件。150 毫秒内检查一次，不等待主界面或持续读凭据。
            var refresh=new System.Windows.Forms.Timer { Interval=150 };
            refresh.Tick+=delegate {
                if (!wake.WaitOne(0) || editing || !Visible || !Enabled || !Sessions.Interactive()) return;
                // 请求可能迟到，恢复和显示都不抢走本人后来切换的窗口焦点。
                if (WindowState==FormWindowState.Minimized) ShowWindow(Handle,4); // SW_SHOWNOACTIVATE
                if (!SetWindowPos(Handle,IntPtr.Zero,0,0,0,0,0x0001|0x0002|0x0010))
                    Unconfirmed=true;
            };
            FormClosed+=delegate { refresh.Stop(); refresh.Dispose(); };
            refresh.Start();
        }

        /// <summary>每次操作后从凭据管理器重新核实，读取失败不得显示已保存或已删除。</summary>
        private void ReadState()
        {
            try
            {
                bool saved=TwinLogin.Saved();
                state.Text=saved ? "已保存分身密码。下次连接时使用，登录失败交给你处理。" :
                    "未保存密码。可继续使用 Windows 自带的登录方式。";
                save.Text=saved ? "更新密码" : "保存密码";
                remove.Enabled=saved;
                Unconfirmed=false;
            }
            catch { Unconfirmed=true; state.Text="Windows 未返回保存状态。请查看凭据管理器。"; remove.Enabled=false; }
        }

        /// <summary>明确区分保存、更新和删除。拒绝或取消后保留原条目，不会自动连接或尝试验证密码。</summary>
        private void Change(bool deleting)
        {
            // 系统验证、删除确认存在时，重复打开请求不能抢走焦点或触发第二次操作。
            if (editing) return;
            editing=true;
            try
            {
                if (deleting)
                {
                    if (MessageBox.Show(this,"仅删除阿芙保存的分身密码。不会更改 Windows 密码，也不会注销当前分身。",
                        "删除已保存的密码",MessageBoxButtons.OKCancel,MessageBoxIcon.Question,
                        MessageBoxDefaultButton.Button2)!=DialogResult.OK) return;
                    TwinLogin.Remove();
                }
                else if (!TwinLogin.Edit(Handle)) return;
                ReadState();
            }
            catch (ArgumentException) { state.Text="未保存。请核对当前 Windows 账户全名并输入账户密码。"; }
            catch { Unconfirmed=true; state.Text="操作未确认。请检查本机凭据管理器，原连接不受影响。"; }
            finally { editing=false; }
        }
    }
}
