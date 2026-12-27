import asyncio
import itertools
from collections.abc import Awaitable, Callable

import pytest

from sonosify import (
    AudioClip,
    AudioClipStream,
    AudioClipTiming,
    ClipContentType,
    ClipStatus,
    InvalidArgumentError,
    LifecycleError,
    NetworkError,
)
from sonosify.clip.media import (
    StreamedAudio,
)
from sonosify.clip.websocket import AudioClipWebSocket


class _Server:
    def __init__(self, streamed: StreamedAudio) -> None:
        self._streamed = streamed

    def remove(self, token: str) -> None:
        self._streamed.close()


class _Player:
    def __init__(self) -> None:
        self.loads = 0
        self.cancellations: list[str] = []

    async def load(self) -> AudioClip:
        self.loads += 1
        return _clip()

    async def cancel(self, clip_id: str) -> None:
        self.cancellations.append(clip_id)


def _clip(clip_id: str = "clip-1", status: ClipStatus | None = None) -> AudioClip:
    return AudioClip(id=clip_id, name="test", app_id="test", status=status)


async def _chunks(streamed: StreamedAudio, count: int) -> list[bytes]:
    def read() -> list[bytes]:
        return list(itertools.islice(streamed.iter_chunks(), count))

    return await asyncio.wait_for(asyncio.to_thread(read), timeout=2.0)


async def _fill_until_a_writer_blocks(handle: AudioClipStream) -> asyncio.Task[None]:
    while True:
        writer = asyncio.create_task(handle.write(b"buffered"))
        await asyncio.sleep(0)
        if not writer.done():
            return writer


@pytest.fixture
def player() -> _Player:
    return _Player()


@pytest.fixture
async def streamed() -> StreamedAudio:
    return StreamedAudio(ClipContentType.WAV)


@pytest.fixture
def websocket() -> AudioClipWebSocket:
    return AudioClipWebSocket("127.0.0.1", timeout_seconds=1.0)


@pytest.fixture
def open_stream(
    player: _Player, streamed: StreamedAudio, websocket: AudioClipWebSocket
) -> Callable[..., AudioClipStream]:
    def open_stream(
        *,
        prebuffer_bytes: int = 0,
        load: Callable[[], Awaitable[AudioClip]] = player.load,
    ) -> AudioClipStream:
        return AudioClipStream(
            streamed=streamed,
            server=_Server(streamed),
            token="token.wav",
            websocket=websocket,
            load=load,
            cancel=player.cancel,
            prebuffer_bytes=prebuffer_bytes,
        )

    return open_stream


async def test_stream_defers_load_until_prebuffer_threshold(
    open_stream: Callable[..., AudioClipStream],
    player: _Player,
    streamed: StreamedAudio,
    websocket: AudioClipWebSocket,
) -> None:
    handle = open_stream(prebuffer_bytes=6)

    await handle.write(b"abc")
    loads_below_threshold = player.loads
    await handle.write(b"def")
    queued = await _chunks(streamed, 1)
    await handle.end()
    websocket.playback(handle.id).observe(_clip(status=ClipStatus.DONE), 1.0)
    finished = await handle.wait_until_finished(timeout_seconds=1.0)

    assert loads_below_threshold == 0
    assert player.loads == 1
    assert queued == [b"abcdef"]
    assert finished.status is ClipStatus.DONE
    assert handle.clip is finished


async def test_stream_has_no_clip_before_it_is_loaded(
    open_stream: Callable[..., AudioClipStream],
) -> None:
    handle = open_stream(prebuffer_bytes=6)

    with pytest.raises(LifecycleError, match="not been loaded"):
        _ = handle.clip


async def test_activation_can_be_awaited_during_prebuffer_and_while_writing(
    open_stream: Callable[..., AudioClipStream], websocket: AudioClipWebSocket
) -> None:
    stream = open_stream(prebuffer_bytes=6)
    await stream.write(b"abc")
    assert stream.timing == AudioClipTiming()
    with pytest.raises(TimeoutError):
        await stream.wait_until_active(timeout_seconds=0)

    activation = asyncio.create_task(stream.wait_until_active())
    await asyncio.sleep(0)
    await stream.write(b"def")
    playback = websocket.playback(stream.id)
    playback.observe(_clip(status=ClipStatus.PENDING), 1.0)
    websocket.playback("other").observe(_clip("other", ClipStatus.ACTIVE), 1.5)
    with pytest.raises(TimeoutError):
        await stream.wait_until_active(timeout_seconds=0.01)

    playback.observe(_clip(status=ClipStatus.ACTIVE), 2.0)
    assert await asyncio.wait_for(activation, timeout=1) == 2.0
    active = stream.timing
    await stream.write(b"ghi")
    await stream.end()
    playback.observe(_clip(status=ClipStatus.ACTIVE), 3.0)
    playback.observe(_clip(status=ClipStatus.DONE), 4.0)
    playback.observe(_clip(status=ClipStatus.DONE), 5.0)
    finished = await stream.wait_until_finished(timeout_seconds=0)

    assert finished.status is ClipStatus.DONE
    assert active == AudioClipTiming(active_at=2.0)
    assert stream.timing == AudioClipTiming(active_at=2.0, finished_at=4.0)
    assert await stream.wait_until_active(timeout_seconds=0) == 2.0


async def test_live_stream_keeps_receiving_reports_after_other_clips_play(
    open_stream: Callable[..., AudioClipStream], websocket: AudioClipWebSocket
) -> None:
    stream = open_stream()
    await stream.write(b"audio")
    for index in range(200):
        other = _clip(f"other-{index}", ClipStatus.DONE)
        websocket.playback(other.id).observe(other, 1.0)

    websocket.playback(stream.id).observe(_clip(status=ClipStatus.ACTIVE), 2.0)
    assert await stream.wait_until_active(timeout_seconds=1) == 2.0
    websocket.playback(stream.id).observe(_clip(status=ClipStatus.DONE), 3.0)
    assert (
        await stream.wait_until_finished(timeout_seconds=1)
    ).status is ClipStatus.DONE


@pytest.mark.parametrize(
    "status",
    [ClipStatus.DONE, ClipStatus.ERROR, ClipStatus.INTERRUPTED, ClipStatus.DISMISSED],
)
async def test_terminal_clip_without_active_wakes_both_waiters(
    open_stream: Callable[..., AudioClipStream],
    websocket: AudioClipWebSocket,
    status: ClipStatus,
) -> None:
    stream = open_stream()
    await stream.write(b"audio")
    activation = asyncio.create_task(stream.wait_until_active())
    completion = asyncio.create_task(stream.wait_until_finished())
    await asyncio.sleep(0)
    playback = websocket.playback(stream.id)
    playback.observe(_clip(status=status), 2.0)
    playback.observe(_clip(status=ClipStatus.ACTIVE), 3.0)
    assert await asyncio.wait_for(activation, timeout=1) is None
    assert (await asyncio.wait_for(completion, timeout=1)).status is status
    assert stream.timing == AudioClipTiming(finished_at=2.0)


async def test_stream_queue_applies_backpressure(
    open_stream: Callable[..., AudioClipStream], streamed: StreamedAudio
) -> None:
    handle = open_stream()
    blocked = await _fill_until_a_writer_blocks(handle)

    await _chunks(streamed, 1)
    await asyncio.wait_for(blocked, timeout=1.0)

    assert blocked.exception() is None
    await handle.abort()


@pytest.mark.parametrize(("loaded", "cancellations"), [(False, []), (True, ["clip-1"])])
async def test_stream_abort_is_idempotent_before_and_after_load(
    open_stream: Callable[..., AudioClipStream],
    player: _Player,
    loaded: bool,
    cancellations: list[str],
) -> None:
    handle = open_stream(prebuffer_bytes=10)
    if loaded:
        await handle.write(b"0123456789")

    await handle.abort()
    await handle.abort()

    with pytest.raises(LifecycleError, match="aborted"):
        await handle.write(b"later")
    assert player.cancellations == cancellations


async def test_stream_rejects_empty_end(
    open_stream: Callable[..., AudioClipStream],
) -> None:
    with pytest.raises(InvalidArgumentError, match="must not be empty"):
        await open_stream().end()


async def test_stream_write_fails_after_player_disconnect(
    open_stream: Callable[..., AudioClipStream], streamed: StreamedAudio
) -> None:
    handle = open_stream()
    streamed.mark_disconnected_threadsafe()

    with pytest.raises(NetworkError, match="disconnected"):
        await handle.write(b"audio")


async def test_stream_close_rejects_later_writes(
    open_stream: Callable[..., AudioClipStream],
) -> None:
    handle = open_stream(prebuffer_bytes=100)
    handle.close()

    with pytest.raises(LifecycleError, match="closed"):
        await handle.write(b"audio")


async def test_abort_unblocks_a_writer_with_a_full_buffer(
    open_stream: Callable[..., AudioClipStream],
    player: _Player,
    streamed: StreamedAudio,
) -> None:
    handle = open_stream()
    writer = await _fill_until_a_writer_blocks(handle)

    await asyncio.wait_for(handle.abort(), timeout=1.0)

    with pytest.raises(NetworkError, match="closed"):
        await asyncio.wait_for(writer, timeout=1.0)
    assert streamed.closed
    assert player.cancellations == ["clip-1"]


@pytest.mark.parametrize("ending", [False, True])
async def test_cancelled_write_or_end_cleans_up_pending_queue_tasks(
    open_stream: Callable[..., AudioClipStream],
    streamed: StreamedAudio,
    ending: bool,
) -> None:
    handle = open_stream()
    filler = await _fill_until_a_writer_blocks(handle)
    filler.cancel()
    await asyncio.wait_for(asyncio.gather(filler, return_exceptions=True), timeout=1.0)
    previous_tasks = asyncio.all_tasks()

    writer = asyncio.create_task(handle.end() if ending else handle.write(b"cancelled"))
    await asyncio.sleep(0)
    blocked = not writer.done()
    writer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(writer, timeout=1.0)

    assert blocked
    assert asyncio.all_tasks() == previous_tasks
    buffered = await _chunks(streamed, 1)
    await handle.write(b"after cancellation")
    while buffered[-1] == b"buffered":
        buffered += await _chunks(streamed, 1)
    assert set(buffered[:-1]) == {b"buffered"}
    assert buffered[-1] == b"after cancellation"


@pytest.mark.parametrize("cancel_wait", [False, True])
async def test_interrupted_completion_wait_leaves_stream_writable(
    open_stream: Callable[..., AudioClipStream],
    streamed: StreamedAudio,
    cancel_wait: bool,
    websocket: AudioClipWebSocket,
) -> None:
    handle = open_stream()
    await handle.write(b"before")
    waiter = asyncio.create_task(
        handle.wait_until_finished(timeout_seconds=None if cancel_wait else 0.01)
    )
    await asyncio.sleep(0)
    if cancel_wait:
        waiter.cancel()
    with pytest.raises(asyncio.CancelledError if cancel_wait else TimeoutError):
        await asyncio.wait_for(waiter, timeout=1.0)
    closed_by_interruption = streamed.closed

    await handle.write(b"after")
    await handle.end()
    websocket.playback(handle.id).observe(_clip(status=ClipStatus.DONE), 1.0)
    result = await handle.wait_until_finished(timeout_seconds=1.0)

    assert not closed_by_interruption
    assert result.status is ClipStatus.DONE
    assert streamed.closed


async def test_prebuffer_is_available_before_load_and_can_exceed_queue_capacity(
    open_stream: Callable[..., AudioClipStream], streamed: StreamedAudio
) -> None:
    received: list[bytes] = []

    async def load() -> AudioClip:
        received.extend(await _chunks(streamed, 1))
        return _clip()

    handle = open_stream(prebuffer_bytes=64, load=load)
    for _ in range(64):
        await asyncio.wait_for(handle.write(b"a"), timeout=1.0)

    assert received == [b"a" * 64]
    assert handle.id == "clip-1"


async def _make_unavailable(
    reason: str, stream: AudioClipStream, streamed: StreamedAudio
) -> None:
    match reason:
        case "close":
            stream.close()
        case "abort":
            await stream.abort()
        case "disconnect":
            streamed.mark_disconnected_threadsafe()
        case "server":
            streamed.close()


_UNAVAILABLE = pytest.mark.parametrize(
    ("reason", "message"),
    [
        ("close", "closed"),
        ("abort", "closed"),
        ("disconnect", "disconnected"),
        ("server", "closed"),
    ],
)


@_UNAVAILABLE
async def test_fetch_waiter_wakes_when_stream_becomes_unavailable(
    open_stream: Callable[..., AudioClipStream],
    streamed: StreamedAudio,
    reason: str,
    message: str,
) -> None:
    stream = open_stream()
    await stream.write(b"audio")
    pending = asyncio.create_task(stream.wait_until_fetched())
    await asyncio.sleep(0)
    await _make_unavailable(reason, stream, streamed)

    with pytest.raises(NetworkError, match=message):
        await asyncio.wait_for(pending, timeout=1)


@_UNAVAILABLE
@pytest.mark.parametrize("loaded", [False, True])
async def test_activation_waiter_wakes_when_stream_becomes_unavailable(
    open_stream: Callable[..., AudioClipStream],
    streamed: StreamedAudio,
    reason: str,
    message: str,
    loaded: bool,
) -> None:
    stream = open_stream()
    if loaded:
        await stream.write(b"audio")
    pending = asyncio.create_task(stream.wait_until_active())
    await asyncio.sleep(0)
    await _make_unavailable(reason, stream, streamed)
    with pytest.raises(NetworkError, match=message):
        await asyncio.wait_for(pending, timeout=1)


@_UNAVAILABLE
async def test_finish_waiter_wakes_when_stream_becomes_unavailable(
    open_stream: Callable[..., AudioClipStream],
    streamed: StreamedAudio,
    reason: str,
    message: str,
    websocket: AudioClipWebSocket,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting = asyncio.Event()
    cancelled = asyncio.Event()

    async def wait_until_finished(*, timeout_seconds: float | None) -> AudioClip:
        waiting.set()
        try:
            return await asyncio.Future()
        finally:
            cancelled.set()

    stream = open_stream()
    await stream.write(b"audio")
    playback = websocket.playback(stream.id)
    monkeypatch.setattr(playback, "wait_until_finished", wait_until_finished)
    pending = asyncio.create_task(stream.wait_until_finished())
    await asyncio.wait_for(waiting.wait(), timeout=1)
    await _make_unavailable(reason, stream, streamed)

    with pytest.raises(NetworkError, match=message):
        await asyncio.wait_for(pending, timeout=1)
    assert cancelled.is_set()
