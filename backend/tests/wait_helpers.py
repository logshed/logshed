"""
Waiting in async tests for something to happen, instead of sleeping a fixed time first.

A fixed sleep before an assert fails whenever the event loop or a worker thread is slow (a busy
CI runner, or a full garbage collection pass that can take 200 to 500 ms) and wastes its whole
length when it is not. Wait for the condition itself, or for the work to finish
(`AlertEvaluator.stop()`, `SyslogParseQueue.close()`), which is exact. A check that something
does not happen still needs a period: `stays_true` says so and checks it all along.
"""

import asyncio
import time
from typing import Callable

import pytest

DEFAULT_TIMEOUT = 5.0


async def wait_until(condition: Callable[[], object], timeout: float = DEFAULT_TIMEOUT, what: str = "") -> None:
    """Poll condition() until it is true; fail the test after timeout seconds."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"{what or 'condition'} not met within {timeout} s")
        await asyncio.sleep(0.005)


async def wait_for_log(caplog: pytest.LogCaptureFixture, text: str, timeout: float = DEFAULT_TIMEOUT) -> None:
    """Wait until text is logged."""
    deadline = time.monotonic() + timeout
    while text not in caplog.text:
        if time.monotonic() > deadline:
            raise AssertionError(f"{text!r} was not logged within {timeout} s; log so far: {caplog.text!r}")
        await asyncio.sleep(0.01)


async def stays_true(condition: Callable[[], object], seconds: float, what: str = "") -> None:
    """
    Check that nothing happens: condition() holds for the whole period, checked throughout, so the
    test fails as soon as it breaks. A slow runner can only make the period longer, so it cannot
    make the check fail.
    """
    deadline = time.monotonic() + seconds
    while True:
        if not condition():
            raise AssertionError(f"{what or 'condition'} stopped holding within {seconds} s")
        if time.monotonic() >= deadline:
            return
        await asyncio.sleep(0.005)
