import asyncio
from unittest.mock import Mock

import pytest

import sonosify.clip.player as player_module
from sonosify import (
    AudioClip,
    AudioClipOptions,
    ClipContentType,
    ClipStatus,
    SpeakerClient,
    streaming_wav_header,
)
from sonosify.clip.websocket import AudioClipWebSocket

_OPTIONS = AudioClipOptions(app_id="test")


class _Stream:
    def __init__(self) -> None:
        self.writes: list[bytes] = []
        self.ended = asyncio.Event()
        self.aborted = False
        self.closed = False
        self.abort_error: Exception | None = None
        self.clip = AudioClip(id="pcm-1", name="pcm", app_id="test")

    async def write(self, data: bytes) -> None:
        self.writes.append(data)

    async def end(self) -> None:
        self.ended.set()

    async def _wait_for_loaded_clip(self) -> AudioClip:
        await self.ended.wait()
        return self.clip

    async def abort(self) -> None:
        self.aborted = True
        if self.abort_error is not None:
            raise self.abort_error

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def stream() -> _Stream:
    return _Stream()


@pytest.fixture
def stream_factory(monkeypatch: pytest.MonkeyPatch, stream: _Stream) -> Mock:
    async def subscribe(self: object, player_id: str) -> None:
        pass

    factory = Mock(return_value=stream)
    monkeypatch.setattr(AudioClipWebSocket, "subscribe_audio_clips", subscribe)
    monkeypatch.setattr(player_module, "AudioClipStream", factory)
    return factory


@pytest.mark.usefixtures("stream_factory")
async def test_play_pcm_wraps_arbitrary_chunks_and_owns_stream(stream: _Stream) -> None:
    async def chunks():
        yield b"a"
        yield b"bcd"

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        result = await client.play_pcm(
            chunks(),
            options=_OPTIONS,
            sample_rate=24_000,
            local_host="127.0.0.1",
        )

    assert result is stream.clip
    assert stream.writes == [streaming_wav_header(24_000), b"a", b"bcd"]
    assert stream.ended.is_set() and stream.closed and not stream.aborted


async def test_play_pcm_prebuffers_the_header_and_whole_frames(
    stream_factory: Mock,
) -> None:
    async def chunks():
        yield b"ab"

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        await client.play_pcm(
            chunks(),
            options=_OPTIONS,
            sample_rate=24_000,
            prebuffer_seconds=0.1,
            local_host="127.0.0.1",
        )

    assert stream_factory.call_args.kwargs["prebuffer_bytes"] == 44 + 4800


@pytest.mark.usefixtures("stream_factory")
@pytest.mark.parametrize("failure", ["empty", "frame", "producer", "cancel", "timeout"])
async def test_play_pcm_aborts_and_closes_on_failure(
    stream: _Stream, failure: str
) -> None:
    started = asyncio.Event()

    async def chunks():
        if failure == "empty":
            return
        if failure == "frame":
            yield b"a"
        elif failure == "producer":
            raise LookupError("producer failed")
        else:
            yield b"ab"
            started.set()
            await asyncio.Event().wait()

    expected = {
        "producer": LookupError,
        "cancel": asyncio.CancelledError,
        "timeout": TimeoutError,
    }.get(failure, ValueError)
    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        playback = asyncio.create_task(
            client.play_pcm(
                chunks(),
                options=_OPTIONS,
                sample_rate=24_000,
                timeout_seconds=0.05 if failure == "timeout" else 1,
                local_host="127.0.0.1",
            )
        )
        if failure == "cancel":
            await asyncio.wait_for(started.wait(), timeout=1)
            playback.cancel()
        with pytest.raises(expected):
            await asyncio.wait_for(playback, timeout=2)

    assert stream.writes[0] == streaming_wav_header(24_000)
    assert stream.aborted and stream.closed


@pytest.mark.parametrize("prebuffer", [-1.0, float("nan"), float("inf")])
async def test_play_pcm_validates_before_opening_stream(
    stream_factory: Mock, prebuffer: float
) -> None:
    async def chunks():
        yield b"ab"

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(ValueError, match="prebuffer_seconds"):
            await client.play_pcm(
                chunks(),
                options=_OPTIONS,
                sample_rate=24_000,
                prebuffer_seconds=prebuffer,
            )

    stream_factory.assert_not_called()


@pytest.mark.usefixtures("stream_factory")
async def test_play_pcm_preserves_producer_error_if_abort_fails(
    stream: _Stream,
) -> None:
    stream.abort_error = RuntimeError("player unreachable")

    async def chunks():
        raise LookupError("producer failed")
        yield b""  # pragma: no cover

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(LookupError, match="producer failed"):
            await client.play_pcm(
                chunks(),
                options=_OPTIONS,
                sample_rate=24_000,
                local_host="127.0.0.1",
            )

    assert stream.closed


@pytest.mark.parametrize("operation", ["data", "stream", "prepare"])
async def test_hosting_audio_after_close_is_rejected_without_a_server(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    server_factory = Mock()
    monkeypatch.setattr(player_module, "AudioClipServer", server_factory)
    client = SpeakerClient("192.0.2.1", uid="RINCON_1")
    await client.close()

    with pytest.raises(RuntimeError, match="client is closed"):
        match operation:
            case "data":
                await client.play_audio_clip_data(b"wav", options=_OPTIONS)
            case "stream":
                await client.stream_audio_clip(options=_OPTIONS)
            case "prepare":
                await client.prepare_audio()

    server_factory.assert_not_called()


async def test_closing_during_prepare_leaves_no_server_or_subscription_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subscribing = asyncio.Event()
    release = asyncio.Event()
    events: list[str] = []

    class Server:
        def close(self) -> None:
            events.append("server closed")

    async def subscribe(self: object, player_id: str) -> None:
        subscribing.set()
        await release.wait()

    async def close(self: object) -> None:
        events.append("websocket closed")

    monkeypatch.setattr(AudioClipWebSocket, "subscribe_audio_clips", subscribe)
    monkeypatch.setattr(AudioClipWebSocket, "close", close)
    monkeypatch.setattr(player_module, "AudioClipServer", Server)
    client = SpeakerClient("192.0.2.1", uid="RINCON_1")

    preparing = asyncio.create_task(client.prepare_audio())
    await asyncio.wait_for(subscribing.wait(), timeout=1)
    closing = asyncio.create_task(client.close())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(preparing, closing), timeout=1)

    assert events == ["server closed", "websocket closed"]


async def test_failed_command_removes_the_hosted_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Server:
        port = 4321

        def __init__(self) -> None:
            self.clips: dict[str, object] = {}

        def add(self, clip: object) -> str:
            self.clips["token.mp3"] = clip
            return "token.mp3"

        def remove(self, token: str) -> None:
            del self.clips[token]

        def close(self) -> None:
            pass

    async def subscribe(self: object, player_id: str) -> None:
        pass

    async def send_command(self: object, *args: object) -> dict[str, object]:
        raise ConnectionError("player unreachable")

    server = Server()
    monkeypatch.setattr(player_module, "AudioClipServer", lambda: server)
    monkeypatch.setattr(AudioClipWebSocket, "subscribe_audio_clips", subscribe)
    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(ConnectionError, match="player unreachable"):
            await client.play_audio_clip_data(
                b"mp3",
                options=_OPTIONS,
                content_type=ClipContentType.MPEG,
                local_host="127.0.0.1",
            )

    assert server.clips == {}


@pytest.mark.parametrize("status", [ClipStatus.DISMISSED, ClipStatus.ERROR])
@pytest.mark.parametrize("prebuffer_seconds", [0, 0.001])
@pytest.mark.parametrize("terminal_in_load", [True, False])
async def test_play_pcm_returns_terminal_status_with_full_queue(
    monkeypatch: pytest.MonkeyPatch,
    status: ClipStatus,
    prebuffer_seconds: float,
    terminal_in_load: bool,
) -> None:
    queue_full = asyncio.Event()
    clip = AudioClip(
        id="early",
        name="pcm",
        app_id="test",
        status=status if terminal_in_load else None,
    )
    commands = []

    async def subscribe(self, player_id):
        pass

    async def command(self, header, options):
        commands.append(header["command"])
        return clip.model_dump(by_alias=True)

    async def terminal(self, clip_id, *, timeout_seconds=None):
        assert not terminal_in_load
        await asyncio.wait_for(queue_full.wait(), timeout=1)
        return clip.model_copy(update={"status": status})

    async def chunks():
        for index in range(40):
            if index == 31:
                queue_full.set()
            yield bytes(960)
        pytest.fail("producer continued after the queue filled")

    # The player acknowledges the load but never requests the HTTP body.
    monkeypatch.setattr(AudioClipWebSocket, "subscribe_audio_clips", subscribe)
    monkeypatch.setattr(AudioClipWebSocket, "send_command", command)
    monkeypatch.setattr(AudioClipWebSocket, "wait_for_audio_clip", terminal)
    async with SpeakerClient("127.0.0.1", uid="RINCON_1") as client:
        result = await client.play_pcm(
            chunks(),
            options=_OPTIONS,
            sample_rate=24_000,
            prebuffer_seconds=prebuffer_seconds,
            timeout_seconds=2,
        )
    assert result.status is status
    assert commands == ["loadAudioClip"]


@pytest.mark.usefixtures("stream_factory")
async def test_pcm_source_starts_before_header_acknowledgement(
    monkeypatch: pytest.MonkeyPatch, stream: _Stream
) -> None:
    started = asyncio.Event()
    write = stream.write
    header = streaming_wav_header(24_000)

    async def delayed_write(data):
        if data == header:
            await asyncio.wait_for(started.wait(), timeout=1)
        await write(data)

    async def chunks():
        started.set()
        yield b"ab"

    monkeypatch.setattr(stream, "write", delayed_write)
    async with SpeakerClient("127.0.0.1", uid="RINCON_1") as client:
        await client.play_pcm(chunks(), options=_OPTIONS, sample_rate=24_000)
    assert stream.writes == [header, b"ab"]
