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
                print("[bg] error:", e, flush=True)
                traceback.print_exc()
            except Exception:
                pass
            self.signals.err.emit(e)
            return
        self.signals.ok.emit(result)


_POOL = QThreadPool()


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
    if on_ok:
        signals.ok.connect(on_ok)
    if on_err:
        signals.err.connect(on_err)
    _POOL.start(_Task(fn, args, kwargs, signals))
    return signals


def set_threads(n: int):
    _POOL.setMaxThreadCount(max(1, n))
