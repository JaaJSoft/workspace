"""Make a test fail where a loop without end would hang the suite."""

import ctypes
import threading
from contextlib import contextmanager


class _Overrun(BaseException):
    """Thrown into the test's thread; no ``except Exception`` catches it."""


@contextmanager
def deadline(seconds):
    """Fail the test when the block still runs after *seconds*.

    Python code is interrupted where it stands, a call into a C library once
    it returns.
    """
    thread = ctypes.c_ulong(threading.get_ident())
    timer = threading.Timer(
        seconds,
        ctypes.pythonapi.PyThreadState_SetAsyncExc,
        (thread, ctypes.py_object(_Overrun)),
    )
    timer.start()
    try:
        yield
    except _Overrun:
        raise AssertionError(f"still running after {seconds} seconds") from None
    finally:
        timer.cancel()
