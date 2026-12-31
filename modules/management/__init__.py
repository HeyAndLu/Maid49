"""任务管理与数据中心。计划与等待、任务分发、日志、行程、体力、数据和消费防重。"""

from functools import wraps
import threading
import weakref


def frame_value(read):
    """只复用同一不可写帧的纯识别结果。每个读取器每线程仅记一帧，不持有图像或操作凭据。"""
    last=threading.local()

    @wraps(read)
    def current(frame):
        if frame is None or not hasattr(frame,"flags") or frame.flags.writeable:
            return read(frame)
        entry=getattr(last,"entry",None)
        if entry is not None and entry[0]() is frame:
            return entry[1]
        value=read(frame)
        last.entry=(weakref.ref(frame),value)
        return value

    return current
