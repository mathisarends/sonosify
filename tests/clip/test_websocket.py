from __future__ import annotations

import asyncio
import json
import ssl
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosedError
from websockets.protocol import State

import sonosify.clip.websocket as websocket_module
from sonosify import AudioClip, LocalAPIError, NetworkError
from sonosify.clip.websocket import AudioClipWebSocket


class _Connection:
    def __init__(self, *responses: str, send_error: Exception | None = None) -> None:
        self._responses = list(responses)
        self._incoming: asyncio.Queue[str | Exception] = asyncio.Queue()
        self._send_error = send_error
        self._awaiting_response = False
        self.state = State.OPEN
        self.sent: list[str] = []
        self.close_calls = 0

    async def send(self, payload: str) -> None:
        if self._send_error is not None:
            raise self._send_error
        if self._awaiting_response:
            raise AssertionError("commands were sent concurrently")
        self._awaiting_response = True
        self.sent.append(payload)
        self._incoming.put_nowait(self._responses.pop(0))

    async def recv(self) -> str:
        response = await self._incoming.get()
        self._awaiting_response = False
        if isinstance(response, Exception):
            raise response
        return response

    def emit(self, message: str | Exception) -> None:
        self._incoming.put_nowait(message)

    async def close(self) -> None:
        self.close_calls += 1
        self.state = State.CLOSED


@pytest.fixture
async def transport() -> AsyncIterator[AudioClipWebSocket]:
    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=1.0)
    yield transport
    await transport.close()


async def test_websocket_transport_reuses_connection_and_accepts_player_tls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(
        '[{"success": true}, {"id": "clip-1"}]',
        '[{"success": true}, {}]',
    )
    calls: list[dict[str, Any]] = []

    async def connect(uri: str, **kwargs: Any) -> _Connection:
        calls.append({"uri": uri, **kwargs})
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    first, second = await asyncio.gather(
        transport.send_command(
            {"namespace": "audioClip:1", "command": "loadAudioClip"},
            {"name": "Agent"},
        ),
        transport.send_command(
            {"namespace": "audioClip:1", "command": "cancelAudioClip"},
            {"clipId": "clip-1"},
        ),
    )
    await transport.close()

    assert first == {"id": "clip-1"}
    assert second == {}
    assert len(calls) == 1
    assert calls[0]["uri"] == "wss://192.168.1.10:1443/websocket/api"
    assert calls[0]["subprotocols"] == ["v1.api.smartspeaker.audio"]
    assert calls[0]["proxy"] is None
    assert calls[0]["ssl"].verify_mode == ssl.CERT_NONE
    assert [json.loads(payload) for payload in connection.sent] == [
        [
            {"namespace": "audioClip:1", "command": "loadAudioClip"},
            {"name": "Agent"},
        ],
        [
            {"namespace": "audioClip:1", "command": "cancelAudioClip"},
            {"clipId": "clip-1"},
        ],
    ]
    assert connection.close_calls == 1


async def test_websocket_transport_reconnects_when_player_closed_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = _Connection('[{"success": true}, {"id": "clip-1"}]')
    second = _Connection('[{"success": true}, {}]')
    connections = iter((first, second))
    connect_calls = 0

    async def connect(*args: object, **kwargs: object) -> _Connection:
        nonlocal connect_calls
        connect_calls += 1
        return next(connections)

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    await transport.send_command({"command": "loadAudioClip"})
    first.state = State.CLOSED
    await transport.send_command({"command": "cancelAudioClip"})
    await transport.close()

    assert connect_calls == 2
    assert first.close_calls == 1
    assert second.close_calls == 1


async def test_websocket_transport_discards_failed_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = _Connection(send_error=OSError("connection lost"))
    recovered = _Connection('[{"success": true}, {}]')
    connections = iter((failed, recovered))

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return next(connections)

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    with pytest.raises(NetworkError, match="request failed"):
        await transport.send_command({"command": "loadAudioClip"})
    await transport.send_command({"command": "cancelAudioClip"})
    await transport.close()

    assert failed.close_calls == 1
    assert recovered.close_calls == 1


async def test_websocket_transport_wraps_connect_failure_as_network_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def connect(*args: object, **kwargs: object) -> _Connection:
        raise OSError("no route to host")

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    with pytest.raises(NetworkError, match="connection failed"):
        await transport.send_command({"command": "loadAudioClip"})


async def test_websocket_transport_rejects_invalid_json_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection("not json")

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    with pytest.raises(LocalAPIError, match="invalid WebSocket response"):
        await transport.send_command({"command": "loadAudioClip"})
    await transport.close()


async def test_websocket_transport_rejects_malformed_response_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection('{"success": true}')

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    with pytest.raises(LocalAPIError, match="invalid WebSocket response"):
        await transport.send_command({"command": "loadAudioClip"})
    await transport.close()


async def test_websocket_transport_closes_a_connection_it_cannot_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unreadable = _Connection("not json")
    readable = _Connection('[{"success": true}, {}]')
    connections = iter((unreadable, readable))

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return next(connections)

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=1.0)
    with pytest.raises(LocalAPIError, match="invalid WebSocket response"):
        await transport.send_command({"command": "loadAudioClip"})
    await transport.send_command({"command": "cancelAudioClip"})
    await transport.close()

    assert unreadable.close_calls == 1
    assert readable.close_calls == 1


async def test_websocket_transport_preserves_sonos_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(
        '[{"success": false, "type": "globalError"}, '
        '{"errorCode": "ERROR_COMMAND_FAILED"}]'
    )

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    with pytest.raises(LocalAPIError) as excinfo:
        await transport.send_command({"command": "loadAudioClip"})
    await transport.close()
    assert excinfo.value.response["type"] == "globalError"
    assert excinfo.value.error_details().sonos_code == "ERROR_COMMAND_FAILED"


async def test_websocket_transport_routes_audio_clip_status_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection(
        '[{"success": true}, {}]',
        '[{"success": true}, {"id": "clip-1"}]',
    )

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    await transport.subscribe_audio_clips("RINCON_1")
    await transport.send_command({"command": "loadAudioClip"})
    connection.emit(
        '[{"namespace": "audioClip:1", "type": "audioClipStatus"}, '
        '{"audioClips": [{"id": "clip-1", "name": "Agent", '
        '"appId": "com.example.agent", "status": "DONE"}]}]'
    )
    playback = transport.playback("clip-1")
    result = await asyncio.wait_for(playback.wait_until_finished(), timeout=1.0)
    await transport.close()

    assert result.status == "DONE"
    assert json.loads(connection.sent[0])[0]["command"] == "subscribe"


async def test_websocket_transport_subscribes_to_audio_clips_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection('[{"success": true}, {}]')

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    await transport.subscribe_audio_clips("RINCON_1")
    await transport.subscribe_audio_clips("RINCON_1")
    await transport.close()

    assert len(connection.sent) == 1


async def test_websocket_transport_accepts_event_before_command_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    connection = _Connection('[{"success": true}, {"id": "clip-1"}]')
    connection.emit(
        '[{"namespace": "audioClip:1", "type": "audioClipStatus"}, '
        '{"audioClips": [{"id": "clip-1", "name": "Agent", '
        '"appId": "com.example.agent", "status": "ACTIVE"}]}]'
    )
    connection.emit(
        '[{"namespace": "audioClip:1", "type": "audioClipStatus"}, '
        '{"audioClips": [{"id": "clip-1", "name": "Agent", '
        '"appId": "com.example.agent", "status": "DONE"}]}]'
    )

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)

    transport = AudioClipWebSocket("192.168.1.10", timeout_seconds=3.0)
    before_load = time.monotonic()
    response = await transport.send_command({"command": "loadAudioClip"})
    after_load = time.monotonic()
    playback = transport.playback("clip-1")
    event = await asyncio.wait_for(playback.wait_until_finished(), timeout=1.0)
    await transport.close()

    assert response == {"id": "clip-1"}
    assert event.status == "DONE"
    active = await asyncio.wait_for(playback.wait_until_active(), timeout=1)
    assert before_load <= active <= playback.timing(None).finished_at <= after_load


@pytest.mark.parametrize(
    ("status", "started"), [("ACTIVE", True), ("DISMISSED", False)]
)
async def test_load_reply_can_report_playback_without_a_status_event(
    monkeypatch: pytest.MonkeyPatch,
    transport: AudioClipWebSocket,
    status: str,
    started: bool,
) -> None:
    clip = {"id": "clip", "name": "Agent", "appId": "test", "status": status}
    connection = _Connection(json.dumps([{"success": True}, clip]))

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return connection

    monkeypatch.setattr(websocket_module, "connect", connect)
    await transport.send_command({"command": "loadAudioClip"})
    playback = transport.playback("clip")
    active = await asyncio.wait_for(playback.wait_until_active(), timeout=1)
    assert (active is not None) is started
    assert (playback.timing(None).finished_at is None) is started


@pytest.mark.parametrize("cancel_during_send", [False, True])
async def test_cancelled_command_discards_late_reply(
    monkeypatch: pytest.MonkeyPatch,
    transport: AudioClipWebSocket,
    cancel_during_send: bool,
) -> None:
    sent = asyncio.Event()
    first = _Connection()
    second = _Connection('[{"success": true}, {"id": "clip-2"}]')
    connections = iter((first, second))

    async def send(payload: str) -> None:
        first.sent.append(payload)
        sent.set()
        if cancel_during_send:
            await asyncio.Event().wait()

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return next(connections)

    monkeypatch.setattr(first, "send", send)
    monkeypatch.setattr(websocket_module, "connect", connect)
    command = asyncio.create_task(transport.send_command({"command": "loadAudioClip"}))
    await asyncio.wait_for(sent.wait(), timeout=1.0)
    command.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(command, timeout=1.0)

    assert first.close_calls == 1
    first.emit('[{"success": true}, {"id": "clip-1"}]')
    result = await transport.send_command({"command": "loadAudioClip"})
    assert result == {"id": "clip-2"}


@pytest.mark.parametrize("wait_before_close", [False, True])
async def test_close_fails_clip_waiters_and_allows_a_fresh_connection(
    monkeypatch: pytest.MonkeyPatch,
    transport: AudioClipWebSocket,
    spawn: Callable[..., asyncio.Task[AudioClip]],
    wait_before_close: bool,
) -> None:
    first = _Connection('[{"success": true}, {}]')
    second = _Connection('[{"success": true}, {"id": "clip-2"}]')
    connections = iter((first, second))

    async def connect(*args: object, **kwargs: object) -> _Connection:
        return next(connections)

    monkeypatch.setattr(websocket_module, "connect", connect)

    await transport.subscribe_audio_clips("RINCON_1")
    playback = transport.playback("clip-1")
    waiter: Awaitable[AudioClip] = playback.wait_until_finished()
    if wait_before_close:
        waiter = spawn(waiter)
        await asyncio.sleep(0)
    await transport.close()
    with pytest.raises(NetworkError, match="connection closed"):
        await asyncio.wait_for(waiter, timeout=1.0)
    with pytest.raises(NetworkError, match="connection closed"):
        await asyncio.wait_for(playback.wait_until_active(), timeout=1.0)

    await transport.send_command({"command": "loadAudioClip"})
    second.emit(
        '[{"namespace": "audioClip:1", "type": "audioClipStatus"}, '
        '{"audioClips": [{"id": "clip-2", "name": "test", '
        '"appId": "test", "status": "DONE"}]}]'
    )
    playback = transport.playback("clip-2")
    result = await asyncio.wait_for(playback.wait_until_finished(), timeout=1.0)
    assert result.status == "DONE"


async def _lose_the_player(connection: _Connection) -> None:
    connection.state = State.CLOSED
    connection.emit(ConnectionClosedError(None, None))
    await asyncio.sleep(0)


async def _receive_garbage(connection: _Connection) -> None:
    connection.emit("not json")
    await asyncio.sleep(0)


async def _cancel_every_other_task(connection: _Connection) -> None:
    for task in asyncio.all_tasks() - {asyncio.current_task()}:
        task.cancel()
    await asyncio.sleep(0)


@pytest.mark.parametrize(
    "interrupt", [_lose_the_player, _receive_garbage, _cancel_every_other_task]
)
async def test_prepared_subscription_is_restored_before_load(
    monkeypatch: pytest.MonkeyPatch,
    transport: AudioClipWebSocket,
    interrupt: Callable[[_Connection], Awaitable[None]],
) -> None:
    ok = '[{"success": true}, {}]'
    first = _Connection(ok)
    second = _Connection(ok, '[{"success": true}, {"id": "clip-2"}]')
    connections = iter((first, second))

    async def connect(*args, **kwargs):
        return next(connections)

    monkeypatch.setattr(websocket_module, "connect", connect)
    await transport.subscribe_audio_clips("RINCON_1")
    await interrupt(first)
    result = await transport.send_command({"command": "loadAudioClip"})

    assert result == {"id": "clip-2"}
    assert first.close_calls == 1
    assert [json.loads(message)[0] for message in second.sent] == [
        {
            "namespace": "audioClip:1",
            "command": "subscribe",
            "playerId": "RINCON_1",
        },
        {"command": "loadAudioClip"},
    ]
