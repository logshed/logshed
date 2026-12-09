"""
A line in LogShed's own log when logs sent to it were lost: dropped because the ingest queue,
syslog's parse queue or the kernel's UDP receive buffer was full, or refused by the database.

The ingest path counts these losses without a line for each. The lines it does write cannot be
relied on to reach the log table at that moment: a queue-full warning goes into the queue that is
full, and the pipeline's own logger is never stored (it would feed back into itself). So once a
minute this compares the counts with the last report and, when they grew, waits for room in the
ingest queue and writes one line, which the "LogShed's Own Failures" alert preset matches.
"""

import asyncio
import logging
import time
from typing import Callable, Optional

from app.collectors.syslog import get_udp_receive_errors
from app.core.pipeline import get_dropped_count, get_store_failed_count, ingest_room, wait_for_ingest_room

# Stored as app "ingest" of host logshed, like the ingest API's own lines
logger = logging.getLogger("app.ingest")

CHECK_INTERVAL = 60.0
# Free places the ingest queue needs before the line is written, so the line is not lost too
REPORT_ROOM = 100


def lost_total() -> int:
    # UDP datagrams the kernel dropped count from when the syslog listener started (None before)
    return get_dropped_count() + get_store_failed_count() + (get_udp_receive_errors() or 0)


class LostLogsReporter:
    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._reported = lost_total()
        # Start of the period the next line covers: the last check that found nothing new
        self._since = clock()

    def pending(self) -> bool:
        return lost_total() > self._reported

    def check(self) -> Optional[str]:
        """The line to write, or None: when logs were lost since the last line and the queue has room for it."""
        lost = lost_total() - self._reported
        if lost < 0:
            # The counters went back (only tests reset them): start again from here
            self._reported = lost_total()
            lost = 0
        if lost == 0:
            self._since = self._clock()
            return None
        if not ingest_room(REPORT_ROOM):
            return None
        now = self._clock()
        minutes = max(1, round((now - self._since) / 60))
        self._reported += lost
        self._since = now
        return (
            f"LogShed lost {lost:,} log{'s' if lost != 1 else ''} in the last {minutes} "
            f"minute{'s' if minutes != 1 else ''}: it could not keep up (a full queue or UDP receive buffer), "
            "or the database refused them."
        )

    async def run(self) -> None:
        while True:
            await asyncio.sleep(CHECK_INTERVAL)
            if self.pending():
                await wait_for_ingest_room(REPORT_ROOM, CHECK_INTERVAL)
            line = self.check()
            if line:
                logger.warning(line)
