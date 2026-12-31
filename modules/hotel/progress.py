"""分账号保存本模块的动作凭据。浏览不落盘，记录不能授予输入权限。"""
import hashlib
import os
import json
from modules.management.resources import state_paths
from modules.session.account import profiles
from modules.hotel.hotel_session import insist


class RecordFile:
    """调用方持有任务互斥。只按已核实的自动账号定位文件，不接受外部路径和旧版内容。"""

    def __init__(self,ctx):
        self.ctx=ctx
        owner=ctx._menu_owner
        insist(profiles.owner_mode(owner)==profiles.AUTO and ctx.hotel_window_ok(),'旅馆进度须核实自动账号')
        self.key=hashlib.sha256(('hotel/v1/'+owner).encode('utf8')).hexdigest()
        self.path=state_paths.ROOT/'旅馆进度'/(self.key+'.jsonl')
        self.size=0

    def _current(self):
        """仅接受本机新目录的普通文件，不跟随重定向，不回退到其他账号。"""
        f=self.path
        insist(f.resolve()==f and not f.is_symlink() and not f.parent.is_symlink(),'旅馆记录位置异常')
        if not f.exists():
            return 0
        stat=f.stat()
        insist(f.is_file() and stat.st_nlink==1 and stat.st_size<=16*1024*1024,
               '旅馆记录类型或容量异常，保留文件')
        return stat.st_size

    def read(self):
        """只读自己的连续步骤。损坏、末行未完成或另一任务写入时不得补单。"""
        try:
            self.size=self._current()
            if not self.size:
                return
            with self.path.open('rb') as fh:
                for i,line in enumerate(fh,1):
                    if i%128==0:
                        self.ctx.check()
                    row=json.loads(line)
                    insist(line.endswith(b'\n') and isinstance(row,dict) and row.pop('scope',None)==self.key
                           and type(row.get('n')) is int and row['n']==i
                           and all(isinstance(row.get(k),str) for k in ('state','step','result'))
                           and type(row.get('time')) is int,'旅馆记录不属于当前账号或尚未写完')
                    yield row
            insist(self.size==self._current(),'旅馆记录被其他任务更改，保留原件')
        except (OSError,ValueError,TypeError,KeyError) as error:
            # 记录错误没有判定画面。先交公共层保留类型和调用点，对外仍用脱敏提示。
            from modules.recovery import incidents
            incidents.signal(self.ctx,'exception',error=error,text_only=True)
            raise RuntimeError('当前账号旅馆记录不可读，保留原件') from None

    def append(self,row,*,nested=False):
        """在送出前持久记录准备。写入失败使当前 Journal 失效，不以猜测继续。"""
        try:
            buf=(json.dumps(dict(row,scope=self.key),ensure_ascii=False,separators=(',',':'))+'\n').encode('utf8')
            # 同笔插入只使用父单预留，不在已扣券后再次索要完整的 16 KiB。
            # 原准备留足发出、有限的子步、实收附记和最终回读，临近容量边缘先守住收尾空间。
            reserve=16*1024 if row['state'] in ('准备','插入准备','导航再定位','货架','续查','续核实收','续核选卡','续核补位','续订待查','退房续查') else 0
            if nested:
                insist(row['state']=='插入准备','旅馆插入步骤类型异常')
                reserve=4*1024
            insist(self._current()==self.size and self.size+len(buf)+reserve<=16*1024*1024,
                   '旅馆进度发生变化或超出容量，保留原件')
            self.path.parent.mkdir(parents=True,exist_ok=True)
            with self.path.open('ab' if self.size or self.path.exists() else 'xb') as fh:
                insist(fh.tell()==self.size and self.path.resolve()==self.path,'旅馆记录已改变')
                insist(fh.write(buf)==len(buf),'旅馆记录未写完')
                fh.flush()
                os.fsync(fh.fileno())
            self.size+=len(buf)
        except OSError as error:
            from modules.recovery import incidents
            incidents.signal(self.ctx,'exception',error=error,text_only=True,pending=True)
            raise RuntimeError('无法保存本账号旅馆进度，不附带文件或账号信息') from None
