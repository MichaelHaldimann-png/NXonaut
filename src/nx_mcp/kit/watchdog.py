"""A cooperative time limit for development snippets (``nx_dev_python``).

A snippet runs on NX's UI thread, so nothing outside it can pre-empt it. :func:`deadline`
installs a ``sys.settrace`` hook on that thread for the snippet only: at each Python
call and line after the limit it raises :class:`ProbeTimeout`, so a Python loop stops
and the host rolls the snippet back. One blocking NX call (a native step that never
returns to Python) cannot be interrupted: the limit acts when it returns.

:class:`ProbeTimeout` is a ``BaseException``: an ``except Exception`` in the snippet or
in the code it calls cannot swallow it (Python also removes a trace hook whose call
raised, so a swallowed stop would let the loop run on). The hook is removed (the
previous one restored) when the block ends, whatever happens, so tools never run traced.
A one-line spin (``while True: pass``) sends the trace hook no events on Python 3.10, so
a timer thread also raises :class:`ProbeSignal` in the snippet's thread at the deadline
(``PyThreadState_SetAsyncExc``); it is cancelled, and a signal still on its way taken,
when the block ends. NX-free.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys
import threading
import time
import traceback
from collections.abc import Callable
from typing import Any

BACKSTOP_DELAY = 1.0  # seconds after the limit before the timer thread stops a spin
SIGNAL_CHECKS = 100  # Python delivers a signal within a few of these; bounded all the same


class ProbeSignal(BaseException):  # noqa: N818 - raised asynchronously by the backstop
    """The timer thread's stop, turned into :class:`ProbeTimeout` by :func:`deadline`."""


class ProbeTimeout(BaseException):  # noqa: N818 - a stop signal, not an error class
    """The snippet ran past its time limit; ``where`` names the line it was at and
    ``stack`` the innermost frames."""

    def __init__(self, seconds: float, where: str, stack: str) -> None:
        super().__init__(f"stopped after {seconds:g} s at {where}")
        self.seconds = seconds
        self.where = where
        self.stack = stack


def deadline(
    seconds: float | None, *, clock: Callable[[], float] = time.monotonic
) -> contextlib.AbstractContextManager[None]:
    """Stop Python code run in the block after ``seconds`` (None or 0: no limit)."""
    return _Deadline(float(seconds), clock) if seconds else contextlib.nullcontext()


class _Deadline:
    """One limited block. A class, not a generator: the ``__exit__`` of a generator context
    manager is library code the trace hook would stop, leaving the cleanup undone."""

    def __init__(self, seconds: float, clock: Callable[[], float]) -> None:
        self._seconds = seconds
        self._clock = clock
        self._end = 0.0
        self._previous: Any = None
        self._thread = 0
        self._guard = threading.Lock()
        self._open = True
        self._fired = False
        self._timer: threading.Timer | None = None

    def __enter__(self) -> None:
        self._end = self._clock() + self._seconds
        self._thread = threading.get_ident()
        self._previous = sys.gettrace()
        self._timer = threading.Timer(self._seconds + BACKSTOP_DELAY, self._backstop)
        self._timer.daemon = True
        self._timer.start()
        sys.settrace(self._trace)  # last: our own calls never run traced

    def _trace(self, frame, event, arg):
        code = frame.f_code
        if code.co_filename == __file__:  # the block is over: __exit__ removes the hook
            return None
        if self._clock() >= self._end:
            where = f"{code.co_filename}:{frame.f_lineno} in {code.co_name}"
            stack = "".join(traceback.format_stack(frame, limit=6))[-4000:]
            raise ProbeTimeout(self._seconds, where, stack)
        return self._trace

    def _backstop(self) -> None:
        with self._guard:
            if self._open:
                self._fired = True
                ctypes.pythonapi.PyThreadState_SetAsyncExc(
                    ctypes.c_ulong(self._thread), ctypes.py_object(ProbeSignal)
                )

    def __exit__(self, kind, error, tb) -> None:
        stopped = isinstance(error, ProbeSignal)
        try:
            sys.settrace(self._previous)
            with self._guard:
                self._open = False
            if self._timer is not None:
                self._timer.cancel()
            if self._fired and not stopped:
                # The signal is still on its way: take it here, not in the caller. Never
                # clear it with SetAsyncExc(thread, None): that leaves Python 3.11's
                # "look for a signal" flag set for good, and the next function called under
                # a trace hook then loops forever (NX would freeze in the next script).
                for _ in range(SIGNAL_CHECKS):
                    time.sleep(0)
        except ProbeSignal:
            sys.settrace(self._previous)
        if stopped:
            frames = traceback.extract_tb(tb)
            last = frames[-1] if frames else None
            where = f"{last.filename}:{last.lineno} in {last.name}" if last else "unknown"
            stack = "".join(traceback.format_list(frames[-6:]))[-4000:]
            raise ProbeTimeout(self._seconds, where, stack) from None
