"""只托管本次脚本发出的键。应急子进程只会松键，不读取输入、不截图、不存档。"""
from contextlib import contextmanager
import ctypes as ct
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

# 仅主程序的按下路径可计时。独立的应急松键子进程不加载应用程序或计时模块。
if __name__!="__main__":
    from modules.management.orchestration import task_timing

# 虚拟键值来自 Windows SDK。允许集合与 desktop.KEYS 统一，子进程启动不加载图像库。
KEYS={"space":0x20,"esc":0x1b,"f2":0x71,"party":ord("T"),"map":ord("M"),
      **{f"slot{i}":ord(str(i)) for i in range(1,5)},
      "forward":ord("W"),"interact":ord("F"),"skill":ord("E"),"ultimate":ord("Q"),
      "dodge":0x10,"backward":ord("S"),"left":ord("A"),"right":ord("D"),
      # 旅馆独立动作的步行和背包键。只扩充应急松键表，输入权限由 Watch 单独核实。
      "hotel_walk":0x11,"hotel_bag":ord("B")}
# 分别为左、右、中键的 down/up 事件。所有受托键都小于 128，最高位只表示登记或撤销。
MOUSE={1:(0x02,0x04),2:(0x08,0x10),4:(0x20,0x40)}
CODES=frozenset((*KEYS.values(),*MOUSE))
ARM=0x80
ACK=b"K"
# 允许首次启动轻量解释器 4 秒。每次握手上限 350 毫秒，失联绝不继续发按键。
BOOT_LIMIT=4.
ACK_LIMIT=.35


class Mouse(ct.Structure):
    """Windows MOUSEINPUT，最后一项为指针宽度的附加信息，本应用始终填零。"""
    _fields_=[("x",ct.c_long),("y",ct.c_long),("data",ct.c_uint32),("flags",ct.c_uint32),
              ("time",ct.c_uint32),("extra",ct.c_size_t)]


class Key(ct.Structure):
    """Windows KEYBDINPUT，使用原虚拟键和系统映射的扫描码。"""
    _fields_=[("vk",ct.c_uint16),("scan",ct.c_uint16),("flags",ct.c_uint32),
              ("time",ct.c_uint32),("extra",ct.c_size_t)]


class Data(ct.Union):
    """输入联合体只用键盘和鼠标成员，大小按系统最大成员对齐。"""
    _fields_=[("mouse",Mouse),("key",Key)]


class Event(ct.Structure):
    """一次独立的 INPUT。type 0 为鼠标，1 为键盘。"""
    _fields_=[("kind",ct.c_uint32),("data",Data)]


def event(code,down,scan=0):
    """将允许的键码、布尔方向和扫描码构造成一个事件，不向系统发出输入。"""
    if type(code) is not int or code not in CODES or type(down) is not bool:
        raise ValueError("不允许的脚本按键")
    item=Event()
    if code in MOUSE:
        item.data.mouse.flags=MOUSE[code][0 if down else 1]
    else:
        item.kind=1
        # KEYEVENTF_KEYUP 为 2。只产生指定游戏键，不产生 Unicode 文本或任意键序列。
        item.data.key=Key(code,scan,0 if down else 2,0,0)
    return item


def emit(code,down):
    """提交一项经校验的键鼠事件。系统未接受该事件时报告失败，不假设窗口已经处理。"""
    item=event(code,down,ct.windll.user32.MapVirtualKeyW(code,0) if code not in MOUSE else 0)
    if ct.windll.user32.SendInput(1,ct.byref(item),ct.sizeof(item))!=1:
        raise OSError("系统未接受键鼠事件")


def release(code):
    """子进程只允许抬起已报备的键。系统拒绝时至多再试两次，不能无限等待解锁。"""
    for attempt in range(3):
        try:
            emit(code,False)
            return
        except OSError:
            if attempt==2:
                raise
            time.sleep(.035)


def serve(source,sink,up):
    """读取父进程的单字节登记指令，逐次确认。断管、退出或格式异常只释放仍登记的键。"""
    armed={}
    ok=True
    try:
        sink.write(ACK)
        sink.flush()
        while True:
            # 只等待本任务专用匿名管道。父进程关闭或被终止后 read 立即返回空。
            raw=source.read(1)
            if not raw or raw==b"\x00":
                break
            code=raw[0]&0x7f
            begin=bool(raw[0]&ARM)
            if code not in CODES or (code in armed)==begin:
                ok=False
                break
            if begin:
                armed[code]=None
            else:
                del armed[code]
            sink.write(ACK)
            sink.flush()
    except (OSError,ValueError):
        ok=False
    finally:
        for code in reversed(armed):
            try:
                up(code)
            except Exception:
                # 某一键的系统调用异常也必须继续松开其余登记，父端据非零退出码报告。
                ok=False
    return 0 if ok else 1


class RelayCloseError(RuntimeError):
    """释放子进程或应答线程退出未确认。该类型也覆盖启动握手失败后的清理异常。"""


class Relay:
    """本次输入任务的释放进程。无网络、无命名通道，父端不保留任何按键历史。"""

    def __init__(self):
        """启动随当前解释器的固定脚本，握手失败则在允许任何按下动作前结束。"""
        exe=Path(sys.executable).resolve().with_name("python.exe")
        script=Path(__file__).resolve()
        self.child=subprocess.Popen([str(exe),"-IB","-X","utf8",str(script),"--release-only"],
                                    stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                                    cwd=script.parent,bufsize=0,creationflags=subprocess.CREATE_NO_WINDOW)
        self.messages=queue.Queue(maxsize=2)
        self.reader=threading.Thread(target=self._listen,daemon=True)
        try:
            self.reader.start()
            self._receive(BOOT_LIMIT)
        except BaseException:
            self.close()
            raise

    def _listen(self):
        """独立等待应答，不让系统管道读取卡住任务线程或延长按键。"""
        try:
            while self.child.stdout.read(1)==ACK:
                self.messages.put_nowait(True)
        except (OSError,ValueError,queue.Full):
            pass
        finally:
            try:
                self.messages.put_nowait(False)
            except queue.Full:
                pass

    def _receive(self,timeout):
        """在给定上限内确认子进程仍可接管释放，否则抛错。"""
        try:
            alive=self.messages.get(timeout=timeout)
        except queue.Empty:
            alive=False
        if not alive or not self.alive():
            raise RuntimeError("按键释放进程未响应，已停止")

    def alive(self):
        """只检查本次子进程和应答线程是否仍然在运行，返回布尔值。"""
        return self.child.poll() is None and self.reader.is_alive()

    def _send(self,value):
        """按下之前、抬起之后各发送一字节，同一时刻至多有一个请求。"""
        if not self.alive() or self.child.stdin.write(bytes([value]))!=1:
            raise RuntimeError("按键释放进程已退出")
        self._receive(ACK_LIMIT)

    def arm(self,code):
        """预先登记允许的键号，只有收到回执才准许父进程按下。"""
        self._send(code|ARM)

    def disarm(self,code):
        """父进程确实发出抬起后撤销登记。"""
        self._send(code)

    def close(self):
        """关闭管道并核实托管键的处理结果。任何收尾失败均由调用方作为独立警告转交。"""
        try:
            try:
                self.child.stdin.close()
            finally:
                # 即使写端报告断管，仍要等待子进程回传最终结果。两秒后交给本人，不能强杀松键进程。
                try:
                    if self.child.wait(timeout=2)!=0:
                        raise RuntimeError("释放进程未确认处理完全部登记")
                finally:
                    # 子进程尚未退出时不能在主线程关闭仍在阻塞读取的管道。
                    if self.child.poll() is not None:
                        self.child.stdout.close()
                        if self.reader.ident is not None:
                            # 管道已经结束，最多再给应答线程一次常规握手时限完成清理。
                            self.reader.join(ACK_LIMIT)
                            if self.reader.is_alive():
                                raise RuntimeError("释放应答线程退出未确认")
        except Exception as exc:
            raise RelayCloseError("未确认释放进程退出，请检查键鼠状态") from exc


class PressRevoked(RuntimeError):
    """准备完成后、系统调用前已撤销本次按键。不是松键失败，也不是送达回执。"""


class PressStopped(RuntimeError):
    """尚未交给系统。只携带停机原因，退出短锁后再通知看护并释放已持键。"""

    def __init__(self,reason):
        super().__init__(reason)
        self.reason=reason


class _LiftReceipt:
    """每笔脚本按下独占。抬键已交系统和子端确认撤销分别由实际完成的线程置位。"""

    __slots__=("lifted","disarmed")

    def __init__(self):
        self.lifted=False
        self.disarmed=False


class Ownership:
    """每次任务单独登记持键，取消线程、正常退出及异常路径按同一组锁协调。"""

    def __init__(self,link,check,failed,send=emit,*,before_emit=None,after_emit=None):
        """check 在托管应答后锁外准备。两个短回调只核内存和即时状态，不等待、不读图、不落盘。"""
        self.link=link
        self.check=check
        self.failed=failed
        self.emit=send
        self.before_emit=before_emit
        self.after_emit=after_emit
        # 锁内只存错误，退出后由执行线程交公共诊断。可选计时不能截断已发送回执。
        self.rejection_error=None
        self.lift_error=None
        self.timing_error=None
        # 外层看护只在登记已撤回、托管锁已经释放后接收拒绝原因。应急松键进程从不绑定此回调。
        self.on_rejected=None
        self.on_revoked=None
        self.on_stopped=None
        # 管道协议一次只允许一个请求。等待应答不能占住本地抬键锁，尤其是 W + 疾跑。
        self.channel=threading.Lock()
        self.lock=threading.RLock()
        self.keys={}
        self.registered=set()
        self.generation=0
        self.channel_failed=False

    @property
    def active(self):
        """返回是否仍有脚本持有的键，不暴露按键历史。"""
        with self.lock:
            return bool(self.keys)

    def _exchange(self,code,*,arm):
        """串行收发单字节应答。失联后不把迟到的 ACK 交给另一笔，关闭管道时仍由子端兜底。"""
        with self.channel:
            if self.channel_failed:
                raise RuntimeError("松键托管应答不明，未继续登记")
            try:
                (self.link.arm if arm else self.link.disarm)(code)
            except BaseException as exc:
                self.channel_failed=True
                self.failed(exc)
                raise
        if not arm:
            with self.lock:
                self.registered.remove(code)

    def _lift(self,code):
        """在本地锁内抬键，返回首次错误。两次均失败时保留持键及应急登记。"""
        first=None
        for attempt in range(2):
            try:
                self.emit(code,False)
                break
            except Exception as exc:
                if attempt:
                    self.failed(exc)
                    raise RuntimeError("未确认松键，已停止并保留释放登记") from exc
                first=exc
                if self.lift_error is None:
                    self.lift_error=exc
                self.failed()
        # 只有 emit 正常返回才算系统接受抬键。子端收尾或键表变空都不能补这个标记。
        self.keys[code].lifted=True
        del self.keys[code]
        return first

    def _up(self,code):
        with self.lock:
            if code not in self.keys:
                return
            receipt=self.keys[code]
            first=self._lift(code)
        self._exchange(code,arm=False)
        receipt.disarmed=True
        if first is not None:
            raise RuntimeError("首次松键失败，已补发松开并停止任务") from first

    def release_all(self):
        """先逆序完成所有本地抬键，再处理撤销应答。使并发准备中的旧许可失效。"""
        errors=[]
        released=[]
        with self.lock:
            self.generation+=1
            for code in reversed(tuple(self.keys)):
                try:
                    receipt=self.keys[code]
                    self._lift(code)
                    released.append((code,receipt))
                except Exception as exc:
                    errors.append(exc)
        for code,receipt in released:
            try:
                self._exchange(code,arm=False)
                receipt.disarmed=True
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise ExceptionGroup("释放按键时发生异常，已停止任务",errors)

    def _down(self,code):
        """先登记并在锁外核窗、准备原票。发送与抬键共用短锁，撤权后不能恢复旧动作。"""
        receipt=_LiftReceipt()
        with self.lock:
            if code in self.registered or code in self.keys:
                raise RuntimeError("同一个键不能重复按下")
            generation=self.generation
            self.registered.add(code)
        self._exchange(code,arm=True)
        attempted=False
        try:
            permit=self.check(code)
            with self.lock:
                if code not in self.registered or code in self.keys:
                    raise RuntimeError("准备期间按键登记已变化，未发送")
                if generation!=self.generation:
                    raise PressRevoked("准备期间已撤销按键，未发送")
                if self.before_emit is not None:
                    self.before_emit(code,permit)
                # 先登记可能按下。系统返回异常时同样抬键，不能撤销可能送达的原票。
                self.keys[code]=receipt
                attempted=True
                self.emit(code,True)
                if self.after_emit is not None:
                    self.after_emit(code,permit)
        except BaseException as error:
            if attempted:
                self.failed()
                self._up(code)
            else:
                try:
                    # W 已按、Shift 未按时，先在锁外锁存停止并松 W，再等 Shift 的撤销应答。
                    if isinstance(error,PressStopped) and self.on_stopped is not None:
                        self.on_stopped(error.reason)
                finally:
                    self._exchange(code,arm=False)
            raise
        return receipt

    def _notify_rejection(self,code,error,*,releasing):
        """锁外通知失败。反馈异常不能掩盖原有停机、撤销登记或松键故障。"""
        if self.on_rejected is not None:
            try:
                self.on_rejected(code,error,releasing=releasing)
            except Exception as failure:
                if self.rejection_error is None:
                    self.rejection_error=failure
                error.add_note("本次拒绝通知未完成，原输入状态不变")

    @contextmanager
    def press(self,code):
        """先登记、重查、再按下；按下调用自身抛错或工作线程提前退出也执行同一释放路径。"""
        if type(code) is not int or code not in CODES:
            raise ValueError("未知的脚本键码")
        try:
            receipt=self._down(code)
        except Exception as error:
            self._notify_rejection(code,error,releasing=False)
            # 在 _down 成功撤销应急登记且退出双锁后，仅交给看护分辨同窗平移。其他异常原样上抛。
            if isinstance(error,PressRevoked) and self.on_revoked is not None:
                self.on_revoked()
            raise
        try:
            # 只记已成功发出的按下类型，不捕获用户键鼠。即便计时失败也必须进入下方松键路径。
            try:
                task_timing.sent(code in MOUSE)
            except Exception as error:
                if self.timing_error is None:
                    self.timing_error=error
            yield receipt
        finally:
            try:
                self._up(code)
            except Exception as error:
                self._notify_rejection(code,error,releasing=True)
                raise


if __name__=="__main__":
    # 只供父进程创建的无窗口子进程调用。控制台或缺少专用管道时没有任何操作。
    if (sys.argv[1:]!=["--release-only"] or sys.stdin is None or sys.stdout is None
            or sys.stdin.isatty() or sys.stdout.isatty()):
        raise SystemExit(2)
    raise SystemExit(serve(sys.stdin.buffer,sys.stdout.buffer,release))
