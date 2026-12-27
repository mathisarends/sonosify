import asyncio
import json
from collections.abc import AsyncIterator, Callable
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from websockets.asyncio.client import ClientConnection
from websockets.protocol import State

import sonosify.clip.player as player_module
import sonosify.clip.websocket as websocket_module
from sonosify import (
    AudioClip,
    AudioClipOptions,
    ClipContentType,
    ClipStatus,
    InvalidArgumentError,
    LifecycleError,
    NetworkError,
    SpeakerClient,
    streaming_wav_header,
)
from sonosify.clip.media import HostedAudio
from sonosify.clip.timing import ClipPlayback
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


class _Server:
    port = 4321

    def __init__(self, closed: list[str]) -> None:
        self.added: list[tuple[bytes, str]] = []
        self.removed: list[str] = []
        self._closed = closed

    def add(self, clip: HostedAudio) -> str:
        self.added.append((clip.audio, clip.content_type))
        clip.record_request_threadsafe()
        clip.mark_fetched_threadsafe()
        return "token.wav"

    def remove(self, token: str) -> None:
        self.removed.append(token)

    def close(self) -> None:
        self._closed.append("server")


class _WebSocket:
    def __init__(self, closed: list[str]) -> None:
        self._closed = closed
        self.subscriptions: list[str] = []
        self.commands: list[tuple[dict[str, object], dict[str, object]]] = []
        self.reply: dict[str, object] = {
            "id": "clip-1",
            "name": "Agent",
            "appId": "com.example.agent",
        }
        self.command_error: Exception | None = None
        self.close_error: Exception | None = None

    async def subscribe_audio_clips(self, player_id: str) -> None:
        self.subscriptions.append(player_id)

    async def send_command(
        self, command: dict[str, object], options: dict[str, object]
    ) -> dict[str, object]:
        self.commands.append((command, options))
        if self.command_error is not None:
            raise self.command_error
        return self.reply

    def playback(self, clip_id: str) -> ClipPlayback:
        playback = ClipPlayback()
        clip = AudioClip(
            id=clip_id,
            name="Agent",
            app_id="com.example.agent",
            status=ClipStatus.ACTIVE,
        )
        playback.observe(clip, 1.0)
        playback.observe(clip.model_copy(update={"status": ClipStatus.DONE}), 2.0)
        return playback

    async def close(self) -> None:
        self._closed.append("websocket")
        if self.close_error is not None:
            raise self.close_error


@pytest.fixture
def closed() -> list[str]:
    return []


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch, closed: list[str]) -> _Server:
    server = _Server(closed)
    monkeypatch.setattr(player_module, "AudioClipServer", lambda: server)
    return server


@pytest.fixture
def websocket(monkeypatch: pytest.MonkeyPatch, closed: list[str]) -> _WebSocket:
    websocket = _WebSocket(closed)
    monkeypatch.setattr(
        player_module, "AudioClipWebSocket", lambda ip, *, timeout_seconds: websocket
    )
    return websocket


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


async def _no_audio() -> AsyncIterator[bytes]:
    return
    yield b""  # pragma: no cover


async def _incomplete_frame() -> AsyncIterator[bytes]:
    yield b"a"


async def _failing_producer() -> AsyncIterator[bytes]:
    raise LookupError("producer failed")
    yield b""  # pragma: no cover


async def _endless_producer() -> AsyncIterator[bytes]:
    yield b"ab"
    await asyncio.Event().wait()


@pytest.mark.usefixtures("stream_factory")
@pytest.mark.parametrize(
    ("produce", "timeout_seconds", "expected"),
    [
        (_no_audio, 1, ValueError),
        (_incomplete_frame, 1, ValueError),
        (_failing_producer, 1, LookupError),
        (_endless_producer, 0.05, TimeoutError),
    ],
    ids=["empty", "frame", "producer", "timeout"],
)
async def test_play_pcm_aborts_and_closes_on_failure(
    stream: _Stream,
    produce: Callable[[], AsyncIterator[bytes]],
    timeout_seconds: float,
    expected: type[Exception],
) -> None:
    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(expected):
            await asyncio.wait_for(
                client.play_pcm(
                    produce(),
                    options=_OPTIONS,
                    sample_rate=24_000,
                    timeout_seconds=timeout_seconds,
                    local_host="127.0.0.1",
                ),
                timeout=2,
            )

    assert stream.writes[0] == streaming_wav_header(24_000)
    assert stream.aborted and stream.closed


@pytest.mark.usefixtures("stream_factory")
async def test_play_pcm_aborts_and_closes_on_cancellation(stream: _Stream) -> None:
    started = asyncio.Event()

    async def chunks() -> AsyncIterator[bytes]:
        yield b"ab"
        started.set()
        await asyncio.Event().wait()

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        playback = asyncio.create_task(
            client.play_pcm(
                chunks(),
                options=_OPTIONS,
                sample_rate=24_000,
                timeout_seconds=1,
                local_host="127.0.0.1",
            )
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        playback.cancel()
        with pytest.raises(asyncio.CancelledError):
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
        with pytest.raises(InvalidArgumentError, match="prebuffer_seconds"):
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
    stream.abort_error = NetworkError("player unreachable")

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(LookupError, match="producer failed"):
            await client.play_pcm(
                _failing_producer(),
                options=_OPTIONS,
                sample_rate=24_000,
                local_host="127.0.0.1",
            )

    assert stream.closed


@pytest.mark.usefixtures("stream_factory")
async def test_play_pcm_reports_an_unexpected_abort_error_with_the_producer_error(
    stream: _Stream,
) -> None:
    stream.abort_error = AttributeError("misspelled")

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(AttributeError, match="misspelled") as excinfo:
            await client.play_pcm(
                _failing_producer(),
                options=_OPTIONS,
                sample_rate=24_000,
                local_host="127.0.0.1",
            )

    assert isinstance(excinfo.value.__context__, LookupError)
    assert stream.closed


@pytest.mark.parametrize("operation", ["data", "stream", "prepare"])
async def test_hosting_audio_after_close_is_rejected_without_a_server(
    monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    server_factory = Mock()
    monkeypatch.setattr(player_module, "AudioClipServer", server_factory)
    client = SpeakerClient("192.0.2.1", uid="RINCON_1")
    await client.close()

    with pytest.raises(LifecycleError, match="client is closed"):
        match operation:
            case "data":
                await client.play_audio_clip_data(b"wav", options=_OPTIONS)
            case "stream":
                await client.stream_audio_clip(options=_OPTIONS)
            case "prepare":
                await client.prepare_audio()

    server_factory.assert_not_called()


@pytest.mark.usefixtures("server")
async def test_closing_during_prepare_leaves_no_server_or_subscription_behind(
    monkeypatch: pytest.MonkeyPatch, websocket: _WebSocket, closed: list[str]
) -> None:
    subscribing = asyncio.Event()
    release = asyncio.Event()

    async def subscribe(player_id: str) -> None:
        subscribing.set()
        await release.wait()

    monkeypatch.setattr(websocket, "subscribe_audio_clips", subscribe)
    client = SpeakerClient("192.0.2.1", uid="RINCON_1")

    preparing = asyncio.create_task(client.prepare_audio())
    await asyncio.wait_for(subscribing.wait(), timeout=1)
    closing = asyncio.create_task(client.close())
    await asyncio.sleep(0)
    release.set()
    await asyncio.wait_for(asyncio.gather(preparing, closing), timeout=1)

    assert closed == ["server", "websocket"]


async def test_failed_command_removes_the_hosted_audio(
    websocket: _WebSocket, server: _Server
) -> None:
    websocket.command_error = ConnectionError("player unreachable")

    async with SpeakerClient("192.0.2.1", uid="RINCON_1") as client:
        with pytest.raises(ConnectionError, match="player unreachable"):
            await client.play_audio_clip_data(
                b"mp3",
                options=_OPTIONS,
                content_type=ClipContentType.MPEG,
                local_host="127.0.0.1",
            )

    assert server.added == [(b"mp3", "audio/mpeg")]
    assert server.removed == ["token.wav"]


async def test_play_audio_clip_data_hosts_audio_and_waits_for_done(
    monkeypatch: pytest.MonkeyPatch, websocket: _WebSocket, server: _Server
) -> None:
    monkeypatch.setattr(player_module, "local_ip_for", lambda ip: "192.168.1.20")

    client = SpeakerClient("192.168.1.10", uid="RINCON_1")
    handle = await client.play_audio_clip_data(b"wav-data", options=_OPTIONS)
    await handle.wait_until_fetched(timeout_seconds=1.0)
    active_at = await handle.wait_until_active(timeout_seconds=1.0)
    finished = await handle.wait_until_finished(timeout_seconds=1.0)
    fetched, status = handle.fetched, finished.status

    assert fetched is True
    assert handle.timing.requested_at is not None
    assert active_at == handle.timing.active_at == 1.0
    assert handle.timing.finished_at == 2.0
    assert status is ClipStatus.DONE
    assert websocket.subscriptions == ["RINCON_1"]
    assert server.added == [(b"wav-data", "audio/wav")]
    assert server.removed == ["token.wav"]
    _, options = websocket.commands[0]
    assert options["streamUrl"] == "http://192.168.1.20:4321/token.wav"


@pytest.mark.usefixtures("server")
async def test_close_releases_http_and_clip_server_if_websocket_close_fails(
    websocket: _WebSocket,
    closed: list[str],
    owned_http_clients: list[httpx2.AsyncClient],
) -> None:
    websocket.close_error = RuntimeError("websocket close failed")
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")
    await client.prepare_audio()

    with pytest.raises(RuntimeError, match="websocket close failed"):
        await client.close()

    assert closed == ["server", "websocket"]
    assert client.is_closed
    (http,) = owned_http_clients
    assert http.is_closed
    await client.close()


async def test_prepare_audio_reuses_identity_subscription_and_server(
    monkeypatch: pytest.MonkeyPatch, closed: list[str]
) -> None:
    server = _Server(closed)
    factory = Mock(return_value=server)
    incoming = asyncio.Queue()
    connection = Mock(spec=ClientConnection)
    connection.state = State.OPEN
    connection.send.side_effect = lambda payload: incoming.put_nowait(
        '[{"success": true}, {}]'
    )
    connection.recv.side_effect = incoming.get
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(player_module, "AudioClipServer", factory)
    monkeypatch.setattr(websocket_module, "connect", connect)

    async with SpeakerClient("192.168.1.10", uid="known") as client:
        await asyncio.gather(client.prepare_audio(), client.prepare_audio())
        closed_early = bool(closed)

    connect.assert_awaited_once()
    connection.send.assert_awaited_once()
    header, _ = json.loads(connection.send.await_args.args[0])
    assert header["command"] == "subscribe" and header["playerId"] == "known"
    factory.assert_called_once()
    assert not closed_early
    assert closed == ["server"]


@pytest.mark.parametrize("status", [ClipStatus.DISMISSED, ClipStatus.ERROR])
@pytest.mark.parametrize("prebuffer_seconds", [0, 0.001])
@pytest.mark.parametrize("terminal_in_load", [True, False])
async def test_play_pcm_returns_terminal_status_if_the_player_never_fetches_the_audio(
    monkeypatch: pytest.MonkeyPatch,
    websocket: _WebSocket,
    status: ClipStatus,
    prebuffer_seconds: float,
    terminal_in_load: bool,
) -> None:
    playback = ClipPlayback()
    clip = AudioClip(
        id="early",
        name="pcm",
        app_id="test",
        status=status if terminal_in_load else None,
    )
    websocket.reply = clip.model_dump(by_alias=True)

    async def chunks():
        for index in range(40):
            if index == 31 and not terminal_in_load:
                playback.observe(clip.model_copy(update={"status": status}), 1.0)
            yield bytes(960)
        pytest.fail("producer continued after the queue filled")

    monkeypatch.setattr(websocket, "playback", lambda clip_id: playback)
    async with SpeakerClient("127.0.0.1", uid="RINCON_1") as client:
        result = await client.play_pcm(
            chunks(),
            options=_OPTIONS,
            sample_rate=24_000,
            prebuffer_seconds=prebuffer_seconds,
            timeout_seconds=2,
        )
    assert result.status is status
    assert [header["command"] for header, _ in websocket.commands] == ["loadAudioClip"]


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
