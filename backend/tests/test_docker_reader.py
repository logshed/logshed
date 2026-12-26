"""Which lines the Docker reader stores: long lines, mixed stdout and stderr, reconnects and stopped containers."""

import asyncio
import datetime
import email.utils

import httpx
import pytest

from app.collectors.docker_collector import ContainerLogStream
from app.core.pipeline import KeyedMultilineAssembler

PART = 16384  # Docker cuts a longer line into parts of this many bytes
CID = "d" * 64


@pytest.fixture(autouse=True)
def short_backoff(monkeypatch):
    monkeypatch.setattr("app.collectors.docker_collector._CONTAINER_INITIAL_BACKOFF", 0.01)


def stamp(second: float) -> str:
    """Docker's timestamp for a moment in one fixed minute."""
    nanos = round(second * 1_000_000_000)
    return f"2026-12-20T10:00:{nanos // 1_000_000_000:02d}.{nanos % 1_000_000_000:09d}Z"


def unix(second: float) -> float:
    return datetime.datetime(2026, 12, 20, 10, 0, tzinfo=datetime.timezone.utc).timestamp() + second


def frame(text: str | bytes, second: float = 1.0, stream: int = 1) -> bytes:
    """One frame of the multiplexed log: a timestamped line, or part of one when text has no newline."""
    payload = f"{stamp(second)} ".encode() + (text if isinstance(text, bytes) else text.encode())
    return bytes([stream, 0, 0, 0]) + len(payload).to_bytes(4, "big") + payload


def parts(text: str) -> list[str]:
    """A line as Docker cuts it; the last part has the newline."""
    return [text[i:i + PART] for i in range(0, len(text), PART)][:-1] + [text[(len(text) - 1) // PART * PART:] + "\n"]


class FakeDocker:
    """
    A Docker client whose log requests each answer with the next script: a list of chunks, where
    an exception is raised, a callable is called and an asyncio.Event is waited for. A request
    after the last script gets 404. The events stream reads the events queue.
    """

    def __init__(self, *scripts, tty: bool = False, headers: dict | None = None, inspect_status: int = 200):
        self.scripts = list(scripts)
        self.tty = tty
        self.headers = headers or {}
        self.inspect_status = inspect_status
        self.running: list[dict] = []
        self.requests: list[dict] = []
        self.events: asyncio.Queue = asyncio.Queue()

    async def get(self, url, **kwargs):
        docker = self

        class Response:
            status_code = docker.inspect_status if url.startswith(f"/containers/{CID}") else 200

            def raise_for_status(self):
                pass

            def json(self):
                return docker.running if url == "/containers/json" else {"Config": {"Tty": docker.tty}}

        return Response()

    def stream(self, method, url, params=None, **kwargs):
        docker = self
        is_events = url == "/events"
        script = None
        if not is_events:
            self.requests.append(params)
            script = self.scripts.pop(0) if self.scripts else None

        class Response:
            status_code = 200 if is_events or script is not None else 404
            headers = docker.headers

            def raise_for_status(self):
                pass

            async def aiter_lines(self):
                while True:
                    yield await docker.events.get()

            async def aiter_bytes(self):
                for step in script:
                    if isinstance(step, Exception):
                        raise step
                    if isinstance(step, asyncio.Event):
                        await step.wait()
                    elif callable(step):
                        step()
                    else:
                        yield step

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        return Response()


def recording_assembler() -> tuple[KeyedMultilineAssembler, list[str]]:
    """An assembler that only records the full text of each line it is fed."""
    assembler = KeyedMultilineAssembler()
    stored: list[str] = []

    async def feed(key, entry):
        stored.append(entry["raw"])

    assembler.feed = feed
    return assembler, stored


async def read(docker: FakeDocker, **kwargs) -> list[str]:
    """What the reader stores until the container is gone (404)."""
    assembler, stored = recording_assembler()
    reader = ContainerLogStream(docker, CID, "app", assembler, asyncio.Event(), heartbeat_interval=0, **kwargs)
    await asyncio.wait_for(reader.run(), timeout=10)
    return stored


class TestLongLines:
    """Docker cuts a line at 16 KiB and stamps each part."""

    async def test_a_long_line_is_stored_without_the_timestamps_of_its_parts(self):
        text = "".join(str(i % 10) for i in range(40_000))
        docker = FakeDocker([frame(p, 1 + i / 1000) for i, p in enumerate(parts(text))])
        assert await read(docker) == [text]

    async def test_a_long_tty_line_is_stored_without_the_timestamps_of_its_parts(self):
        text = "".join(str(i % 10) for i in range(40_000))
        raw = b"".join(f"{stamp(1 + i / 1000)} {p}".encode() for i, p in enumerate(parts(text)))
        docker = FakeDocker([raw[i:i + 5000] for i in range(0, len(raw), 5000)], tty=True)
        assert await read(docker) == [text]

    async def test_a_tty_line_over_the_cap_loses_only_the_timestamps(self):
        text = "".join(str(i % 10) for i in range(150_000))
        raw = b"".join(f"{stamp(1 + i / 1000)} {p}".encode() for i, p in enumerate(parts(text)))
        assert "".join(await read(FakeDocker([raw], tty=True))) == text

    async def test_a_line_over_the_cap_is_stored_to_its_end(self):
        text = "".join(str(i % 10) for i in range(70_000))
        docker = FakeDocker([b"".join(frame(p) for p in parts(text))])
        assert "".join(await read(docker)) == text

    async def test_timestamps_the_container_printed_stay(self):
        own = stamp(30)
        # One inside a part, and one that begins the second part, right after Docker's own
        text = f"a {own} b".ljust(PART, "x") + f"{own} c"
        docker = FakeDocker([frame(p) for p in parts(text)])
        assert await read(docker) == [text]

    async def test_a_line_on_stderr_does_not_break_a_long_line_on_stdout(self):
        text = "x" * 20_000
        first, second = parts(text)
        docker = FakeDocker([frame(first, 1), frame("warning\n", 1.001, stream=2), frame(second, 1.002)])
        assert await read(docker) == ["warning", text]

    async def test_a_character_cut_between_two_parts_stays_whole(self):
        line = ("x" * (PART - 1) + "é end\n").encode()
        docker = FakeDocker([frame(line[:PART]), frame(line[PART:])])
        assert await read(docker) == ["x" * (PART - 1) + "é end"]


class TestMixedStreamsAndReconnects:
    """Docker keeps stdout and stderr each in order, but mixes them slightly out of order."""

    async def test_lines_of_both_streams_out_of_order_are_all_stored(self):
        docker = FakeDocker([
            frame("out 1\n", 1.000), frame("out 2\n", 1.009),
            frame("err 1\n", 1.001, stream=2), frame("err 2\n", 1.008, stream=2), frame("out 3\n", 1.010),
        ])
        assert await read(docker) == ["out 1", "out 2", "err 1", "err 2", "out 3"]

    async def test_a_reconnect_stores_no_line_twice_and_keeps_a_late_one(self):
        """The late stderr line was written before the newest line read, and had not arrived when the stream broke."""
        before = [frame("out 1\n", 5.1), frame("err 1\n", 5.0, stream=2), frame("out 2\n", 5.3)]
        docker = FakeDocker(
            [*before, httpx.ReadError("connection lost")],
            [*before, frame("err late\n", 5.2, stream=2), frame("out 3\n", 5.4)],
        )
        assert await read(docker) == ["out 1", "err 1", "out 2", "err late", "out 3"]
        assert docker.requests[1]["since"] == str(int(unix(5)) - 1)

    async def test_a_reconnect_stores_a_stream_first_seen_after_it(self):
        docker = FakeDocker(
            [frame("out\n", 5.1), httpx.ReadError("connection lost")],
            [frame("err\n", 5.0, stream=2), frame("out\n", 5.1)],
        )
        assert await read(docker) == ["out", "err"]

    async def test_a_reconnect_does_not_repeat_the_pieces_of_a_line_over_the_cap(self):
        text = "".join(str(i % 10) for i in range(150_000))
        line = b"".join(frame(p, 5) for p in parts(text))
        docker = FakeDocker([line, httpx.ReadError("connection lost")], [line, frame("next\n", 6)])
        assert "".join(await read(docker)) == text + "next"

    async def test_a_clock_set_back_loses_nothing(self):
        docker = FakeDocker([frame("a\n", 50), frame("b\n", 10), frame("c\n", 11), frame("c\n", 11), frame("d\n", 12)])
        assert await read(docker) == ["a", "b", "c", "c", "d"]

    async def test_a_clock_set_back_while_disconnected_reads_on_by_the_new_clock(self):
        """Docker would send nothing until its clock is past the newest line."""
        docker = FakeDocker(
            [frame("before\n", 50), httpx.ReadError("connection lost")],
            [],
            [frame("after\n", 10)],
            headers={"date": email.utils.formatdate(unix(11), usegmt=True)},
        )
        assert await read(docker) == ["before", "after"]
        assert unix(8) <= int(docker.requests[2]["since"]) <= unix(10)

    async def test_a_right_clock_does_not_restart_the_reading(self):
        """The Date header has whole seconds, so it can be just behind the newest line."""
        docker = FakeDocker(
            [frame("a\n", 11.9), httpx.ReadError("connection lost")],
            [frame("a\n", 11.9), frame("b\n", 12)],
            headers={"date": email.utils.formatdate(unix(11), usegmt=True)},
        )
        assert await read(docker) == ["a", "b"]
