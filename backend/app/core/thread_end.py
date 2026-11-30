"""
Close a thread's cached SQLite connections when the thread ends.

Modules that cache connections per thread keep them in a ``threading.local``. When a worker thread
ends (an executor shut down with its event loop, as each test's loop is), Python frees that
thread's attributes without closing the connections, and Python 3.13 and later warn about each
one (``ResourceWarning: unclosed database``). A connection can be closed only by the thread that
opened it (``check_same_thread``), so this runs the close in the ending thread itself: Python frees
a thread's ``threading.local`` attributes there, as the thread finishes.
"""

import threading
from typing import Any, Callable

# Per thread: id(watched local) -> its _CloseAtThreadEnd
_watchers = threading.local()


class _CloseAtThreadEnd:
    """
    Kept in ``_watchers``. Holds the watched local's attributes for this thread, so they are freed
    no earlier than this object, and closes what they cache when it is freed at the thread's end.
    """

    __slots__ = ("_state", "_close")

    def __init__(self, state: dict[str, Any], close: Callable[[dict[str, Any]], None]):
        self._state = state
        self._close = close

    def __del__(self) -> None:
        try:
            self._close(self._state)
        except Exception:
            # Nothing can report it this late in the thread's life; the connections are freed anyway
            pass


def close_at_thread_end(local: threading.local, close: Callable[[dict[str, Any]], None]) -> None:
    """
    When the calling thread ends, call ``close`` with its attributes on ``local`` (its ``__dict__``).
    Call it whenever the thread starts caching on ``local``: later calls on the same thread do nothing.
    """
    registered = _watchers.__dict__
    key = id(local)
    if key not in registered:
        registered[key] = _CloseAtThreadEnd(local.__dict__, close)
