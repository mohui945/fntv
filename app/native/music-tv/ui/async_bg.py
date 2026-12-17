"""后台任务桥：在 QThreadPool 里跑阻塞 IO，回到 GUI 线程回调。"""
from __future__ import annotations

import traceback

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, pyqtSignal


class _Signals(QObject):
    ok = pyqtSignal(object)
    err = pyqtSignal(object)


class _Task(QRunnable):
    def __init__(self, fn, args, kwargs, signals: _Signals):
        super().__init__()
        self.fn = fn
        self.args = args
        self.kwargs = kwargs
        self.signals = signals

    def run(self):
        try:
            result = self.fn(*self.args, **self.kwargs)
        except Exception as e:  # noqa: BLE001
            try:
                print("[bg] error:", e)
                traceback.print_exc()
            except Exception:
                pass
            try:
                self.signals.err.emit(e)
            except RuntimeError:
                pass
            return
        try:
            self.signals.ok.emit(result)
        except RuntimeError:
            pass   # 应用正在退出，接收方已销毁


_POOL = QThreadPool()

# 还没回结果的信号对象。为什么要留这个强引用：run_bg 的调用方几乎都不接返回值，
# 而 _Task 一旦跑完就把 signals 带进垃圾回收——回调是 QueuedConnection 投递的，
# 接收方的代理对象跟着被回收时，这条已经投出去的事件就可能被直接丢掉。
# 现象是「后台明明已经跑完，前台一直在转圈」。回调一到就从表里摘掉。
_LIVE: set = set()


def _guard(fn):
    if fn is None:
        return None

    def wrapper(value):
        try:
            return fn(value)
        except Exception:
            try:
                import traceback
                traceback.print_exc()
            except Exception:
                pass

    return wrapper


def run_bg(fn, on_ok=None, on_err=None, *args, **kwargs):
    """在后台线程执行 fn(*args, **kwargs)，结果回调到 GUI 线程。"""
    signals = _Signals()
    on_ok = _guard(on_ok)
    on_err = _guard(on_err)
    _LIVE.add(signals)

    def _release(*_a):
        _LIVE.discard(signals)

    signals.ok.connect(_release)
    signals.err.connect(_release)
    if on_ok:
        signals.ok.connect(on_ok)
    if on_err:
        signals.err.connect(on_err)
    _POOL.start(_Task(fn, args, kwargs, signals))
    return signals


def set_threads(n: int):
    _POOL.setMaxThreadCount(max(1, n))
