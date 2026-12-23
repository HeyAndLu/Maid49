"""同一包内两个阿芙的本机任务管道。只传有限的 JSON 消息，急停和保护仍由原看护通道单独负责。"""
from collections import deque
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import sys

import desktop
from devtools import desk_lease as win

# 每次只接收一条消息。64 KiB 覆盖八行计划、周本、配队和文本，不能借此传递整帧、文件或大块数据。
LIMIT=65536
# 固定大小的信箱避免主端失联时无限积压。每次 Tk 轮询只处理前 32 条，保持停止按钮响应。
CAPACITY=160
BURST=32
# 正常轮询约 60 毫秒。没有业务数据时每五轮主动联络，避免长时间只有单向日志。
# 连续约二十一轮没有响应只重建展示和订单连接。输入许可由另一条独立看护通道负责。
PING_MS=300
SILENCE_MS=6500
# 正常业务会覆盖心跳。只在连续五个发送间隔没有往来，或界面轮询本身迟到时记录一条观察。
NOTICE_MS=5*PING_MS
_create=win._api(win._kernel,"CreateNamedPipeW",w.HANDLE,w.LPCWSTR,w.DWORD,w.DWORD,w.DWORD,
                w.DWORD,w.DWORD,w.DWORD,win._PTR)
_listen=win._api(win._kernel,"ConnectNamedPipe",w.BOOL,w.HANDLE,win._PTR)
_disconnect=win._api(win._kernel,"DisconnectNamedPipe",w.BOOL,w.HANDLE)
_mode=win._api(win._kernel,"SetNamedPipeHandleState",w.BOOL,w.HANDLE,win._DWORDP,win._PTR,win._PTR)
_client_pid=win._api(win._kernel,"GetNamedPipeClientProcessId",w.BOOL,w.HANDLE,win._DWORDP)
_client_session=win._api(win._kernel,"GetNamedPipeClientSessionId",w.BOOL,w.HANDLE,win._DWORDP)
_child=win._api(win._wts,"WTSGetChildSessionId",w.BOOL,win._DWORDP)
_sd=win._api(win._adv,"ConvertStringSecurityDescriptorToSecurityDescriptorW",w.BOOL,w.LPCWSTR,
             w.DWORD,c.POINTER(win._PTR),win._PTR)


class _Attributes(c.Structure):
    """SECURITY_ATTRIBUTES 的本机对齐布局。仅给当前用户授权，句柄不能被游戏、启动器继承。"""
    _fields_=[("length",w.DWORD),("descriptor",win._PTR),("inherit",w.BOOL)]


def current_child():
    """查询本机活动控制台对应的子会话，未创建时返回空。权限或其他错误不能当成空桌面。"""
    child=w.DWORD()
    if not _child(c.byref(child)):
        if c.get_last_error()==1168:  # ERROR_NOT_FOUND，首次连接前没有记录。
            return None
        raise c.WinError(c.get_last_error())
    if child.value==0xffffffff:
        return None
    if child.value in (0,win._console()):
        raise RuntimeError("子桌面编号无效")
    return child.value


def _name(viewer,session):
    """按本机查看器号和会话号定位管道。名称不作授权，双方仍按内核信息独立核实进程。"""
    return rf"\\.\pipe\Maid49.Orders.v1.{viewer}.{session}"


def _verify(handle,*,server,session,expected=None,viewer=None):
    """比对系统返回的 PID、会话、用户、管理员令牌及本包解释器，主端另验证查看器的握手记录。"""
    pid,actual=w.DWORD(),w.DWORD()
    win._require((win._host_pid if server else _client_pid)(handle,c.byref(pid)))
    win._require((win._host_session if server else _client_session)(handle,c.byref(actual)))
    if not pid.value or expected is not None and pid.value!=expected:
        raise RuntimeError("任务来源和本次主界面不一致")
    if actual.value!=session or win._session(pid.value)!=session or session==win._session(os.getpid()):
        raise RuntimeError("任务通道不属于当前桌面组合")
    proc=win._open(0x1000,False,pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION，仅取身份。
    win._require(proc)
    try:
        path,length=c.create_unicode_buffer(32768),w.DWORD(32768)
        win._require(win._image(proc,0,path,c.byref(length)))
        if (Path(path.value)!=Path(sys.executable) or win._sid(proc)!=win._sid(win._process())
                or desktop.elevated(pid.value) is not True):
            raise RuntimeError("分身程序、用户或管理员权限不一致")
        if viewer is not None:
            # 这个事件只在 C# 控制器已经验证并授予该子进程许可时存在。只取读状态权，不保留它。
            name=rf"Local\Maid49.Desk.{viewer.nonce}.worker.{pid.value}"
            event=desktop.win32event.OpenEvent(0x100000,False,name)  # SYNCHRONIZE
            try:
                if desktop.win32event.WaitForSingleObject(event,0)!=0:
                    raise RuntimeError("分身未取得本次执行许可")
            finally:
                event.Close()
    finally:
        win._close(proc)
    return pid.value


def _unique(items):
    """对每层 JSON 对象拒绝重复键，避免两端看到不同计划或额度。"""
    data=dict(items)
    if len(items)!=len(data):
        raise ValueError("消息字段有重复")
    return data


def _invalid(value):
    """拒绝 NaN 和无穷大等非标准数字。运行时长和数量另有各自的范围检查。"""
    raise ValueError("消息包含无效数字")


class Pipe:
    """单次连接的非阻塞消息管道。一个句柄只由所属界面线程读写，关闭后不会重连或补投。"""

    def __init__(self,handle,session,lease=None):
        """保存已创建句柄和子会话号。持有 lease 表示子端，主端必须先核实查看器。"""
        self.handle=handle
        self.session=session
        self.lease=lease
        self.online=False
        self.peer=None
        self.outbox=deque()
        self.created=win._ticks()
        self.sent=self.received=0
        self.last_read=self.last_write=self.created
        self.last_poll=self.created
        self.slow=None
        self.yield_to_ui=False
        self.salt=None

    @classmethod
    def serve(cls,lease):
        """仅由握手后的子端建立本地首实例，拒绝网络、其他用户和第二条连接。"""
        lease.check()
        sd=win._PTR()
        # DACL 只授予本用户。拒绝网络令牌，强制高完整性写入，防止低权限窗口提交任务。
        policy="D:P(D;;GA;;;NU)(A;;GA;;;"+win._sid(win._process())+")S:(ML;;NW;;;HI)"
        win._require(_sd(policy,1,c.byref(sd),None))
        try:
            attr=_Attributes(c.sizeof(_Attributes),sd,False)
            # DUPLEX | FIRST_PIPE_INSTANCE。消息边界、非阻塞、仅限本机。缓冲能同时容纳两条最大消息。
            h=_create(_name(lease.viewer_pid,lease.session),3|0x80000,4|2|1|8,1,
                      2*LIMIT,2*LIMIT,0,c.byref(attr))
            win._require(h!=win._INVALID)
            return cls(h,lease.session,lease)
        finally:
            win._free(sd)

    def accept(self):
        """子端只接收查看器已核实的当前主页。主页关闭多久都不会取消本地任务。"""
        if self.online:
            return
        self.lease.check()
        expected=self.lease.main_pid
        if not expected:
            return
        if not _listen(self.handle,None):
            err=c.get_last_error()
            if err==536:  # ERROR_PIPE_LISTENING
                return
            if err!=535:  # ERROR_PIPE_CONNECTED，创建与监听之间已经收到连接。
                raise c.WinError(err)
        self.peer=_verify(self.handle,server=False,session=self.lease.parent,expected=expected)
        if self.peer!=self.lease.main_pid:
            raise RuntimeError("主界面在核对时退出，等待重新接入")
        self.online=True
        # 接受连接之前没有发送任务或心跳的义务，不能把等候另一端的时间统计为通信停顿。
        self.last_read=self.last_write=self.last_poll=win._ticks()
        self.salt=os.urandom(16).hex()
        self.send("hello",self.salt)

    @classmethod
    def join(cls,viewer):
        """在主桌面连接本次查看器已授权的子端。尚在创建时返回空，身份或权限不符立即终止。"""
        child=current_child()
        if child is None or not win.is_console() or viewer.process.poll() is not None:
            raise RuntimeError("主桌面或查看器已变化")
        # SECURITY_IDENTIFICATION，禁止服务端模拟调用者。OPEN_EXISTING，绝不创建路径。
        h=win._connect(_name(viewer.process.pid,child),0xc0000000,0,None,3,0x110000,None)
        if h==win._INVALID:
            if c.get_last_error() in (2,231):  # 尚未创建，或上一个已停止的子端正在退出。
                return None
            raise c.WinError(c.get_last_error())
        obj=cls(h,child)
        try:
            state=w.DWORD(2|1)  # PIPE_READMODE_MESSAGE | PIPE_NOWAIT
            win._require(_mode(h,c.byref(state),None,None))
            obj.peer=_verify(h,server=True,session=child,viewer=viewer)
            obj.online=True
            return obj
        except BaseException:
            obj.close()
            raise

    def send(self,topic,data):
        """每条消息独立带递增序号。过载时仅可舍弃日志和中间进度，不可替换、截断或补发任务。"""
        if not self.online or not self.handle:
            raise RuntimeError("任务连接已关闭")
        if topic in ("line","history","sample") and len(self.outbox)>=CAPACITY-20:
            return
        if topic=="progress" and len(self.outbox)>=CAPACITY-20:
            # 预留二十个位置给账目、等待和终态。收尾状态包含跳过标志，不能因进度限流而消失。
            from devtools import run_history
            if data[2] in (run_history.RESULTS["started"],run_history.RESULTS["step"]):
                return
        if len(self.outbox)>=CAPACITY:
            raise RuntimeError("主界面接收过慢，需重新同步进度")
        order=self.sent+1
        data=json.dumps([order,topic,data],ensure_ascii=False,allow_nan=False,separators=(",",":")).encode("utf-8")
        if not 0<len(data)<=LIMIT:
            raise ValueError("任务信息超出上限")
        self.sent=order
        self.outbox.append(data)

    def exchange(self):
        """每轮收发有限条消息，检查完整边界和递增序号。只返回这次实际读到的有效记录。"""
        if not self.online:
            return []
        now=win._ticks()
        # 心跳和业务消息共用有序队列，非空时绝不插到任务前面。仅记录间隔和队列长度。
        poll_gap=now-self.last_poll
        read_gap=now-self.last_read
        write_gap=now-self.last_write
        self.last_poll=now
        self.yield_to_ui=False
        if now-self.last_write>=PING_MS and not self.outbox:
            self.send("beat",None)
        count=w.DWORD()
        for _ in range(min(BURST,len(self.outbox))):
            data=self.outbox[0]
            win._require(win._write(self.handle,c.c_char_p(data),len(data),c.byref(count),None))
            if not count.value:  # 消息模式 NOWAIT 缓冲不足时整条未写入，下轮仍是同一条。
                break
            if count.value!=len(data):
                raise RuntimeError("任务消息写入不完整")
            self.outbox.popleft()
            self.last_write=now
        rows=[]
        for _ in range(BURST):
            size=w.DWORD()
            win._require(win._peek(self.handle,None,0,None,None,c.byref(size)))
            if not size.value:
                break
            if size.value>LIMIT:
                raise RuntimeError("任务消息长度异常")
            buf=c.create_string_buffer(size.value)
            win._require(win._read(self.handle,buf,len(buf),c.byref(count),None))
            if count.value!=size.value:
                raise RuntimeError("任务消息残缺")
            record=json.loads(buf.raw.decode("utf-8"),object_pairs_hook=_unique,parse_constant=_invalid)
            if (type(record) is not list or len(record)!=3 or type(record[0]) is not int or
                    record[0]!=self.received+1 or type(record[1]) is not str):
                raise ValueError("任务消息乱序或不完整")
            self.received+=1
            self.last_read=now
            if record[1]!="beat" or record[2] is not None:
                rows.append((record[1],record[2]))
            if self.lease is None and record[1] in ("balance","finish"):
                # 余额需要核实本机账号，终态需要先结清本单的界面消息。后续消息按原顺序留在管道里。
                # 下一轮先联络，不能让新一单的开始与上一单的结束在同一帧相互覆盖。
                self.yield_to_ui=True
                break
        silence=now-self.last_read
        # 保留本轮读取前的三个真实间隔，刚好恢复时也能分清本端轮询、收包或发包哪一项曾经变慢。
        # 安全超时始终按收取有效记录后的实际静默判断，观察信息不延长许可或替代回复。
        if max(read_gap,write_gap,poll_gap)>=NOTICE_MS:
            if self.slow is None:
                self.slow=(poll_gap,read_gap,write_gap,len(self.outbox))
        else:
            self.slow=None
        if silence>SILENCE_MS:
            raise TimeoutError(f"任务通道连续 {silence} 毫秒未收到回执，轮询间隔 {poll_gap} 毫秒，距上次发送 {write_gap} 毫秒，待发 {len(self.outbox)} 条")
        return rows

    def delay_notice(self):
        """取出本段通信第一次迟到的状态，返回可公开给本机界面的文字。正常和已报告的区间返回空。"""
        if not self.slow:
            return None
        poll,read,write,queued=self.slow
        # 空元组表示这一次已经报告，下一轮恢复到正常间隔后才重新允许报告。
        self.slow=()
        side="执行端" if self.lease is not None else "主界面"
        return (f"{side}通信间隔 · 刷新 {poll} 毫秒 · 收 {read} 毫秒 · 发 {write} 毫秒"
                f" · 待发 {queued} 条")

    def close(self):
        """丢弃未送达的消息并释放本次连接。原任务由分身继续执行，已提交内容永不重放。"""
        self.outbox.clear()
        self.online=False
        if self.handle:
            if self.lease is not None:
                # 只由服务端断开旧连接，禁止未读消息滞留到下一次握手。已断开的对端无需二次处理。
                _disconnect(self.handle)
            win._close(self.handle)
            self.handle=None
