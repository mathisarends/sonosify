import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, Mock

import httpx2
import pytest
from websockets.asyncio.client import ClientConnection
from websockets.protocol import State

import sonosify.client as client_module
import sonosify.clip.player as player_module
import sonosify.clip.websocket as websocket_module
from sonosify import (
    AudioClip,
    AudioClipOptions,
    ClipLEDBehavior,
    ClipPriority,
    ClipStatus,
    ClipType,
    Favorite,
    LocalAPIError,
    NetworkError,
    PlayMode,
    PositionInfo,
    RepeatMode,
    SpeakerClient,
    SpeakerInfo,
    TransportInfo,
    TransportState,
    UnsupportedFeatureError,
)
from sonosify.clip.websocket import AudioClipWebSocket

_CLIP_OPTIONS = AudioClipOptions(app_id="com.example.agent")


class _RecordingSoap:
    def __init__(self, responses: dict[str, dict[str, str]] | None = None) -> None:
        self.calls: list[tuple[str, str, str, dict[str, object]]] = []
        self._responses = responses or {}

    async def __call__(
        self,
        http: httpx2.AsyncClient,
        endpoint_url: str,
        service_urn: str,
        action: str,
        args: dict[str, object],
    ) -> dict[str, str]:
        self.calls.append((endpoint_url, service_urn, action, dict(args)))
        return self._responses.get(action, {})


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingSoap:
    recorder = _RecordingSoap()
    monkeypatch.setattr(client_module, "soap_call", recorder)
    return recorder


def test_from_speaker_copies_connection_details() -> None:
    speaker = SpeakerInfo(
        ip="192.168.1.10", room_name="Kitchen", uid="RINCON_1", port=1401
    )

    client = SpeakerClient.from_speaker(speaker, timeout_seconds=5.0)

    assert client.ip == "192.168.1.10"
    assert client.port == 1401
    assert client.uid == "RINCON_1"
    assert client.base_url == "http://192.168.1.10:1401"


@pytest.fixture
def owned_http_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> list[httpx2.AsyncClient]:
    created: list[httpx2.AsyncClient] = []
    create = httpx2.AsyncClient

    def record(**kwargs: Any) -> httpx2.AsyncClient:
        http = create(**kwargs)
        created.append(http)
        return http

    monkeypatch.setattr(client_module.httpx2, "AsyncClient", record)
    return created


async def test_context_manager_closes_owned_http_client(
    owned_http_clients: list[httpx2.AsyncClient],
) -> None:
    async with SpeakerClient("192.168.1.10", timeout_seconds=4.0):
        (http,) = owned_http_clients
        open_inside = not http.is_closed

    assert open_inside
    assert http.is_closed
    assert http.timeout.connect == 4.0


async def test_close_closes_local_control_connection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    close_calls = 0

    async def close(self: object) -> None:
        nonlocal close_calls
        close_calls += 1

    monkeypatch.setattr(AudioClipWebSocket, "close", close)

    client = SpeakerClient("192.168.1.10")
    await client.close()

    assert close_calls == 1


async def test_play_audio_clip_sends_local_control_api_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {
            "id": "clip-1",
            "name": "Agent",
            "appId": "com.example.agent",
            "priority": "HIGH",
            "clipType": "VOICE_ASSISTANT",
        }

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1", timeout_seconds=4.0)

    clip = await client.play_audio_clip(
        "http://192.168.1.20/voice.mp3",
        options=AudioClipOptions(
            app_id="com.example.agent",
            name="Agent",
            volume=30,
            priority=ClipPriority.HIGH,
            clip_type=ClipType.VOICE_ASSISTANT,
        ),
    )

    assert clip.id == "clip-1"
    assert calls == [
        (
            {
                "namespace": "audioClip:1",
                "command": "loadAudioClip",
                "playerId": "RINCON_1",
            },
            {
                "name": "Agent",
                "appId": "com.example.agent",
                "priority": "HIGH",
                "clipLEDBehavior": "NONE",
                "streamUrl": "http://192.168.1.20/voice.mp3",
                "volume": 30,
                "clipType": "VOICE_ASSISTANT",
            },
            {},
        )
    ]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"stream_url": "not-a-url"}, "stream_url must be an absolute"),
        ({"http_authorization": "x" * 513}, "http_authorization"),
    ],
)
async def test_play_audio_clip_validates_arguments(
    kwargs: dict[str, str], match: str
) -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    with pytest.raises(ValueError, match=match):
        await client.play_audio_clip(**kwargs, options=_CLIP_OPTIONS)


async def test_play_audio_clip_omits_unset_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    send_command = AsyncMock(
        return_value={"id": "clip-1", "name": "Agent", "appId": "com.example.agent"}
    )
    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.play_audio_clip(
        options=AudioClipOptions(
            app_id="com.example.agent",
            led_behavior=ClipLEDBehavior.WHITE_LED_QUICK_BREATHING,
        )
    )

    _, options = send_command.await_args.args
    assert options == {
        "name": "sonosify",
        "appId": "com.example.agent",
        "priority": "LOW",
        "clipLEDBehavior": "WHITE_LED_QUICK_BREATHING",
    }


async def test_play_audio_clip_includes_http_authorization_option(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {"id": "clip-1", "name": "Agent", "appId": "com.example.agent"}

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.play_audio_clip(options=_CLIP_OPTIONS, http_authorization="Bearer x")

    assert calls[0][1]["httpAuthorization"] == "Bearer x"


async def test_play_audio_clip_data_hosts_audio_and_waits_for_done(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeServer:
        port = 4321

        def __init__(self) -> None:
            self.added: list[tuple[bytes, str]] = []
            self.removed: list[str] = []

        def add(self, clip: Any) -> str:
            self.added.append((clip.audio, clip.content_type))
            clip.mark_fetched()
            return "token.wav"

        def remove(self, token: str) -> None:
            self.removed.append(token)

        def close(self) -> None:
            pass

    subscriptions: list[str] = []
    commands: list[tuple[object, object]] = []

    async def subscribe(self: object, player_id: str) -> None:
        subscriptions.append(player_id)

    async def send_command(
        self: object, command: object, options: object
    ) -> dict[str, object]:
        commands.append((command, options))
        return {
            "id": "clip-1",
            "name": "Agent",
            "appId": "com.example.agent",
        }

    async def wait_for_audio_clip(
        self: object, clip_id: str, *, timeout_seconds: float | None = None
    ) -> AudioClip:
        return AudioClip(
            id=clip_id,
            name="Agent",
            app_id="com.example.agent",
            status=ClipStatus.DONE,
        )

    server = FakeServer()
    monkeypatch.setattr(player_module, "AudioClipServer", lambda: server)
    monkeypatch.setattr(player_module, "_local_ip_for", lambda ip: "192.168.1.20")
    monkeypatch.setattr(
        AudioClipWebSocket,
        "subscribe_audio_clips",
        subscribe,
    )
    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    monkeypatch.setattr(
        AudioClipWebSocket,
        "wait_for_audio_clip",
        wait_for_audio_clip,
    )

    client = SpeakerClient("192.168.1.10", uid="RINCON_1")
    handle = await client.play_audio_clip_data(
        b"wav-data",
        options=_CLIP_OPTIONS,
    )
    await handle.wait_until_fetched(timeout_seconds=1.0)
    finished = await handle.wait_until_finished(timeout_seconds=1.0)
    fetched, status = handle.fetched, finished.status

    assert fetched is True
    assert status is ClipStatus.DONE
    assert subscriptions == ["RINCON_1"]
    assert server.added == [(b"wav-data", "audio/wav")]
    assert server.removed == ["token.wav"]
    assert commands[0][1]["streamUrl"] == ("http://192.168.1.20:4321/token.wav")


@pytest.mark.parametrize(
    ("audio", "content_type", "match"),
    [
        (b"", "audio/wav", "must not be empty"),
        (b"audio", "audio/ogg", "ClipContentType"),
    ],
)
async def test_play_audio_clip_data_validates_local_media(
    audio: bytes, content_type: str, match: str
) -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    with pytest.raises(ValueError, match=match):
        await client.play_audio_clip_data(
            audio,
            content_type=content_type,
            options=_CLIP_OPTIONS,
        )


async def test_stream_audio_clip_defers_load_until_prebuffer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subscriptions: list[str] = []
    commands: list[tuple[object, object]] = []

    async def subscribe(self: object, player_id: str) -> None:
        subscriptions.append(player_id)

    async def send_command(
        self: object, command: object, options: object
    ) -> dict[str, object]:
        commands.append((command, options))
        return {
            "id": "clip-1",
            "name": "Agent",
            "appId": "com.example.agent",
        }

    monkeypatch.setattr(AudioClipWebSocket, "subscribe_audio_clips", subscribe)
    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)

    client = SpeakerClient("192.168.1.10", uid="RINCON_1")
    try:
        stream = await client.stream_audio_clip(
            options=_CLIP_OPTIONS,
            local_host="127.0.0.1",
            prebuffer_bytes=6,
        )
        await stream.write(b"abc")
        assert commands == []
        await stream.write(b"def")
        stream.close()
        clip_id, fetched = stream.id, stream.fetched
    finally:
        await client.close()

    assert clip_id == "clip-1"
    assert fetched is False
    assert subscriptions == ["RINCON_1"]
    assert len(commands) == 1
    assert commands[0][1]["streamUrl"].startswith("http://127.0.0.1:")


@pytest.mark.parametrize(
    ("content_type", "prebuffer_bytes", "match"),
    [
        ("audio/ogg", 0, "ClipContentType"),
        ("audio/wav", -1, "prebuffer_bytes"),
    ],
)
async def test_stream_audio_clip_validates_local_media(
    content_type: str, prebuffer_bytes: int, match: str
) -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    with pytest.raises(ValueError, match=match):
        await client.stream_audio_clip(
            content_type=content_type,
            prebuffer_bytes=prebuffer_bytes,
            options=_CLIP_OPTIONS,
        )


async def test_cancel_audio_clip_rejects_empty_clip_id() -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    with pytest.raises(ValueError, match="clip_id must not be empty"):
        await client.cancel_audio_clip("")


async def test_player_id_wraps_http_errors_as_network_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(500)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = SpeakerClient("192.168.1.10", http_client=http)
        with pytest.raises(NetworkError, match="cannot read Sonos device identity"):
            await client.cancel_audio_clip("clip-1")


async def test_player_id_wraps_unparseable_xml_as_local_api_error() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, text="not xml")

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = SpeakerClient("192.168.1.10", http_client=http)
        with pytest.raises(LocalAPIError, match="invalid device metadata"):
            await client.cancel_audio_clip("clip-1")


async def test_player_id_raises_when_udn_missing() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            text=(
                '<root xmlns="urn:schemas-upnp-org:device-1-0"><device></device></root>'
            ),
        )

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = SpeakerClient("192.168.1.10", http_client=http)
        with pytest.raises(LocalAPIError, match="contains no UDN"):
            await client.cancel_audio_clip("clip-1")


def test_transport_info_coerces_non_string_state_to_none() -> None:
    info = TransportInfo.model_validate({"CurrentTransportState": None})

    assert info.state is None


async def test_cancel_audio_clip_sends_clip_id(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {}

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.cancel_audio_clip("clip-1")

    assert calls[0][0] == {
        "namespace": "audioClip:1",
        "command": "cancelAudioClip",
        "playerId": "RINCON_1",
    }
    assert calls[0][1] == {"id": "clip-1"}


async def test_local_audio_clip_resolves_player_id_from_configured_ip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/xml/device_description.xml"
        return httpx2.Response(
            200,
            text=(
                '<root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
                "<UDN>uuid:RINCON_DIRECT</UDN>"
                "</device></root>"
            ),
        )

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {
            "id": "clip-1",
            "name": "Chime",
            "appId": "com.example.agent",
        }

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = SpeakerClient("192.168.1.10", http_client=http)
        await client.play_audio_clip(options=_CLIP_OPTIONS)
        assert client.uid == "RINCON_DIRECT"

    command = calls[0][0]
    assert isinstance(command, dict)
    assert command["playerId"] == "RINCON_DIRECT"


async def test_player_id_is_fetched_once_and_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    identity_requests = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal identity_requests
        identity_requests += 1
        return httpx2.Response(
            200,
            text=(
                '<root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
                "<UDN>uuid:RINCON_CACHED</UDN>"
                "</device></root>"
            ),
        )

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        return {}

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(handler)) as http:
        client = SpeakerClient("192.168.1.10", http_client=http)
        await client.cancel_audio_clip("clip-1")
        await client.cancel_audio_clip("clip-2")

    assert identity_requests == 1


async def test_close_leaves_externally_provided_http_client_open() -> None:
    http = httpx2.AsyncClient()
    client = SpeakerClient("192.168.1.10", http_client=http)
    await client.close()
    result = http.is_closed
    assert result is False


@pytest.mark.parametrize(
    ("method", "action", "extra_args"),
    [
        ("play", "Play", {"Speed": "1"}),
        ("pause", "Pause", {}),
        ("stop", "Stop", {}),
        ("next", "Next", {}),
        ("previous", "Previous", {}),
    ],
)
async def test_simple_transport_commands(
    recorder: _RecordingSoap, method: str, action: str, extra_args: dict[str, str]
) -> None:
    client = SpeakerClient("192.168.1.10")

    await getattr(client, method)()

    (endpoint, urn, called_action, args) = recorder.calls[0]
    assert endpoint == "http://192.168.1.10:1400/MediaRenderer/AVTransport/Control"
    assert urn == "urn:schemas-upnp-org:service:AVTransport:1"
    assert called_action == action
    assert args == {"InstanceID": "0", **extra_args}


async def test_seek_queue_targets_track_number(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.seek_queue(3)

    assert recorder.calls[0][2] == "Seek"
    assert recorder.calls[0][3] == {
        "InstanceID": "0",
        "Unit": "TRACK_NR",
        "Target": "3",
    }


async def test_seek_targets_relative_time(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.seek("0:01:30")

    assert recorder.calls[0][3] == {
        "InstanceID": "0",
        "Unit": "REL_TIME",
        "Target": "0:01:30",
    }


async def test_shuffle_and_repeat_preserve_each_other(recorder: _RecordingSoap) -> None:
    recorder._responses["GetTransportSettings"] = {"PlayMode": "REPEAT_ONE"}
    client = SpeakerClient("192.168.1.10")

    assert await client.set_shuffle(True) == "SHUFFLE_REPEAT_ONE"

    recorder._responses["GetTransportSettings"] = {"PlayMode": "SHUFFLE"}
    assert await client.set_repeat("off") == "SHUFFLE_NOREPEAT"
    set_calls = [call for call in recorder.calls if call[2] == "SetPlayMode"]
    assert [call[3]["NewPlayMode"] for call in set_calls] == [
        "SHUFFLE_REPEAT_ONE",
        "SHUFFLE_NOREPEAT",
    ]


async def test_set_repeat_without_shuffle_uses_non_shuffled_play_modes(
    recorder: _RecordingSoap,
) -> None:
    recorder._responses["GetTransportSettings"] = {"PlayMode": "NORMAL"}
    client = SpeakerClient("192.168.1.10")

    assert await client.set_repeat("one") == "REPEAT_ONE"


@pytest.mark.parametrize(
    ("current_play_mode", "expected_mode"),
    [
        ("REPEAT_ALL", "SHUFFLE"),
        ("SHUFFLE", "SHUFFLE"),
        ("NORMAL", "SHUFFLE_NOREPEAT"),
    ],
)
async def test_set_shuffle_maps_every_current_repeat_state(
    recorder: _RecordingSoap, current_play_mode: str, expected_mode: str
) -> None:
    recorder._responses["GetTransportSettings"] = {"PlayMode": current_play_mode}
    client = SpeakerClient("192.168.1.10")

    assert await client.set_shuffle(True) == expected_mode


async def test_crossfade_get_and_set(recorder: _RecordingSoap) -> None:
    recorder._responses["GetCrossfadeMode"] = {"CrossfadeMode": "1"}
    client = SpeakerClient("192.168.1.10")

    assert await client.get_crossfade() is True
    await client.set_crossfade(False)

    assert recorder.calls[-1][3]["CrossfadeMode"] == "0"


async def test_configure_sleep_timer(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.configure_sleep_timer("0:30:00")
    await client.configure_sleep_timer(None)

    calls = [call for call in recorder.calls if call[2] == "ConfigureSleepTimer"]
    assert [call[3]["NewSleepTimerDuration"] for call in calls] == ["0:30:00", ""]


async def test_play_uri_sets_transport_uri_then_plays(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.play_uri("http://stream", title="Radio", radio=True)

    actions = [call[2] for call in recorder.calls]
    assert actions == ["SetAVTransportURI", "Play"]
    set_args = recorder.calls[0][3]
    assert set_args["CurrentURI"] == "x-rincon-mp3radio://stream"
    assert "Radio" in set_args["CurrentURIMetaData"]


async def test_play_uri_without_radio_sends_empty_metadata(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.play_uri("http://stream")

    assert recorder.calls[0][3]["CurrentURIMetaData"] == ""


async def test_open_plays_favorite_directly(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")
    favorite = Favorite(title="Jazz", uri="x-sonosapi-stream:1", metadata="<meta/>")

    position = await client.open(favorite)

    assert position is None
    actions = [call[2] for call in recorder.calls]
    assert actions == ["SetAVTransportURI", "Play"]
    assert recorder.calls[0][3]["CurrentURI"] == "x-sonosapi-stream:1"


async def test_open_falls_back_to_play_uri_for_plain_string(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10")

    position = await client.open("http://stream", title="Radio", radio=True)

    assert position is None
    assert recorder.calls[0][2] == "SetAVTransportURI"


async def test_enqueue_uri_returns_parsed_position(recorder: _RecordingSoap) -> None:
    recorder._responses["AddURIToQueue"] = {"FirstTrackNumberEnqueued": "5"}
    client = SpeakerClient("192.168.1.10")

    position = await client.enqueue_uri("http://stream", metadata="<meta/>")

    assert position == 5
    assert recorder.calls[0][3]["EnqueuedURI"] == "http://stream"
    assert recorder.calls[0][3]["EnqueueAsNext"] == "0"


async def test_enqueue_uri_next_flag_maps_to_enqueue_as_next(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.enqueue_uri("http://stream", next_=True)

    assert recorder.calls[0][3]["EnqueueAsNext"] == "1"


async def test_enqueue_uri_returns_none_when_position_missing(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10")

    position = await client.enqueue_uri("http://stream")

    assert position is None


@pytest.mark.parametrize("uid", ["RINCON_1", ""])
async def test_enqueue_uri_with_play_selects_queue_before_seeking(
    recorder: _RecordingSoap, uid: str
) -> None:
    recorder._responses["AddURIToQueue"] = {"FirstTrackNumberEnqueued": "5"}
    identity_requests: list[httpx2.Request] = []

    def device_metadata(request: httpx2.Request) -> httpx2.Response:
        identity_requests.append(request)
        return httpx2.Response(200, text="<root><UDN>uuid:RINCON_1</UDN></root>")

    async with (
        httpx2.AsyncClient(transport=httpx2.MockTransport(device_metadata)) as http,
        SpeakerClient("192.168.1.10", uid=uid, http_client=http) as client,
    ):
        result = await client.enqueue_uri("http://stream", play=True)
    assert result == 5
    assert [call[2] for call in recorder.calls] == [
        "AddURIToQueue",
        "SetAVTransportURI",
        "Seek",
        "Play",
    ]
    assert recorder.calls[1][3] == {
        "InstanceID": "0",
        "CurrentURI": "x-rincon-queue:RINCON_1#0",
        "CurrentURIMetaData": "",
    }
    assert recorder.calls[2][3]["Target"] == "5"
    assert len(identity_requests) == (0 if uid else 1)
    if identity_requests:
        assert identity_requests[0].url.path == "/xml/device_description.xml"


async def test_enqueue_with_play_does_not_switch_source_without_a_position(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10")

    assert await client.enqueue_uri("http://stream", play=True) is None
    assert [call[2] for call in recorder.calls] == ["AddURIToQueue"]


async def test_line_in_uses_explicit_speaker_source(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")
    source = SpeakerInfo(ip="192.168.1.11", room_name="Office", uid="RINCON_SRC")

    await client.line_in(source)

    assert recorder.calls[0][3]["CurrentURI"] == "x-rincon-stream:RINCON_SRC"


async def test_line_in_uses_own_uid_when_no_source_given(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_SELF")

    await client.line_in()

    assert recorder.calls[0][3]["CurrentURI"] == "x-rincon-stream:RINCON_SELF"


async def test_line_in_raises_without_source_or_uid(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    with pytest.raises(ValueError, match="line-in playback requires"):
        await client.line_in()


async def test_tv_requires_speaker_uid() -> None:
    client = SpeakerClient("192.168.1.10")

    with pytest.raises(ValueError, match="tv playback requires"):
        await client.tv()


async def test_tv_plays_optical_input(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_SELF")

    await client.tv()

    assert recorder.calls[0][3]["CurrentURI"] == "x-sonos-htastream:RINCON_SELF:spdif"


async def test_get_volume_reads_master_channel(recorder: _RecordingSoap) -> None:
    recorder._responses["GetVolume"] = {"CurrentVolume": "42"}
    client = SpeakerClient("192.168.1.10")

    volume = await client.get_volume()

    assert volume == 42
    assert recorder.calls[0][3]["Channel"] == "Master"


async def test_set_volume_clamps_to_valid_range(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.set_volume(150)

    assert recorder.calls[0][3]["DesiredVolume"] == "100"


@pytest.mark.parametrize(
    ("delta", "adjustment", "new_volume"),
    [
        (10, "10", 100),
        (-10, "-10", 0),
        (1000, "100", 100),
        (-1000, "-100", 0),
        (0, "0", 42),
    ],
)
async def test_adjust_volume_uses_one_relative_request_and_returns_player_volume(
    recorder: _RecordingSoap, delta: int, adjustment: str, new_volume: int
) -> None:
    recorder._responses["SetRelativeVolume"] = {"NewVolume": str(new_volume)}
    client = SpeakerClient("192.168.1.10")

    assert await client.adjust_volume(delta) == new_volume
    assert len(recorder.calls) == 1
    assert recorder.calls[0][2:] == (
        "SetRelativeVolume",
        {"InstanceID": "0", "Channel": "Master", "Adjustment": adjustment},
    )


async def test_concurrent_volume_adjustments_do_not_overwrite_each_other(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    volume = 40

    async def player(http, endpoint, service, action, args):
        nonlocal volume
        if action == "GetVolume":
            previous = volume
            await asyncio.sleep(0)
            return {"CurrentVolume": str(previous)}
        if action == "SetVolume":
            volume = int(args["DesiredVolume"])
            return {}
        assert action == "SetRelativeVolume"
        volume = max(0, min(100, volume + int(args["Adjustment"])))
        return {"NewVolume": str(volume)}

    monkeypatch.setattr(client_module, "soap_call", player)

    async with SpeakerClient("192.168.1.10") as client:
        await asyncio.gather(*(client.adjust_volume(delta) for delta in (5, 7, -2)))
    assert volume == 50


async def test_group_volume_get_set_and_adjust(recorder: _RecordingSoap) -> None:
    recorder._responses["GetGroupVolume"] = {"CurrentVolume": "20"}
    client = SpeakerClient("192.168.1.10")

    assert await client.get_group_volume() == 20

    await client.set_group_volume(-5)
    set_call = next(call for call in recorder.calls if call[2] == "SetGroupVolume")
    assert set_call[3]["DesiredVolume"] == "0"

    recorder._responses["SetRelativeGroupVolume"] = {"NewVolume": "25"}
    new_volume = await client.adjust_group_volume(500)
    assert new_volume == 25
    assert [call[2] for call in recorder.calls[-2:]] == [
        "SnapshotGroupVolume",
        "SetRelativeGroupVolume",
    ]
    assert recorder.calls[-1][3]["Adjustment"] == "100"
    for endpoint, service, _, args in recorder.calls:
        assert (
            endpoint
            == "http://192.168.1.10:1400/MediaRenderer/GroupRenderingControl/Control"
        )
        assert service == "urn:schemas-upnp-org:service:GroupRenderingControl:1"
        assert args["InstanceID"] == "0"


async def test_mute_get_set_and_toggle(recorder: _RecordingSoap) -> None:
    recorder._responses["GetMute"] = {"CurrentMute": "1"}
    client = SpeakerClient("192.168.1.10")

    assert await client.get_mute() is True

    await client.set_mute(False)
    set_call = next(call for call in recorder.calls if call[2] == "SetMute")
    assert set_call[3]["DesiredMute"] == "0"

    toggled = await client.toggle_mute()
    assert toggled is False


async def test_get_transport_info_parses_response(recorder: _RecordingSoap) -> None:
    recorder._responses["GetTransportInfo"] = {
        "CurrentTransportState": "PLAYING",
        "CurrentTransportStatus": "OK",
        "CurrentSpeed": "1",
    }
    client = SpeakerClient("192.168.1.10")

    info = await client.get_transport_info()

    assert isinstance(info, TransportInfo)
    assert info.state is not None
    assert info.state.value == "PLAYING"


async def test_get_transport_info_treats_unknown_state_as_none(
    recorder: _RecordingSoap,
) -> None:
    recorder._responses["GetTransportInfo"] = {"CurrentTransportState": "BOGUS"}
    client = SpeakerClient("192.168.1.10")

    info = await client.get_transport_info()

    assert info.state is None


async def test_get_position_info_coerces_track_number(recorder: _RecordingSoap) -> None:
    recorder._responses["GetPositionInfo"] = {"Track": "3", "TrackURI": "x-sonos:1"}
    client = SpeakerClient("192.168.1.10")

    info = await client.get_position_info()

    assert isinstance(info, PositionInfo)
    assert info.track == 3
    assert info.track_uri == "x-sonos:1"


async def test_now_playing_assembles_playback_state(recorder: _RecordingSoap) -> None:
    recorder._responses["GetTransportInfo"] = {"CurrentTransportState": "PLAYING"}
    recorder._responses["GetPositionInfo"] = {
        "Track": "1",
        "TrackURI": "x-sonos:1",
        "RelTime": "0:01:00",
        "TrackDuration": "0:03:30",
    }
    client = SpeakerClient("192.168.1.10")

    playback = await client.now_playing()

    assert playback.state is TransportState.PLAYING
    assert playback.relative_time == "0:01:00"
    assert playback.track_duration == "0:03:30"
    assert playback.track is not None
    assert playback.track.uri == "x-sonos:1"


async def test_queue_lists_tracks_with_sequential_positions(
    recorder: _RecordingSoap,
) -> None:
    didl = (
        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
        "<item><dc:title>Song A</dc:title><res>x-1</res></item>"
        "<item><dc:title>Song B</dc:title><res>x-2</res></item>"
        "</DIDL-Lite>"
    )
    recorder._responses["Browse"] = {"Result": didl}
    client = SpeakerClient("192.168.1.10")

    tracks = await client.queue(start=10)

    assert [track.position for track in tracks] == [11, 12]
    assert [track.title for track in tracks] == ["Song A", "Song B"]
    assert recorder.calls[0][1] == "urn:schemas-upnp-org:service:ContentDirectory:1"


async def test_clear_queue_and_remove_queue_item(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.clear_queue()
    assert recorder.calls[0][2] == "RemoveAllTracksFromQueue"

    await client.remove_queue_item(4)
    assert recorder.calls[1][3]["ObjectID"] == "Q:0/4"


async def test_favorites_parses_browse_response(recorder: _RecordingSoap) -> None:
    didl = (
        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
        "<item><dc:title>Jazz FM</dc:title><res>x-rincon:1</res></item>"
        "</DIDL-Lite>"
    )
    recorder._responses["Browse"] = {"Result": didl}
    client = SpeakerClient("192.168.1.10")

    favorites = await client.favorites()

    assert [favorite.title for favorite in favorites] == ["Jazz FM"]
    assert recorder.calls[0][3]["ObjectID"] == "FV:2"


async def test_open_favorite_sets_uri_and_plays(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")
    favorite = Favorite(title="Jazz", uri="x-sonosapi-stream:1", metadata="<meta/>")

    await client.open_favorite(favorite)

    actions = [call[2] for call in recorder.calls]
    assert actions == ["SetAVTransportURI", "Play"]
    assert recorder.calls[0][3]["CurrentURIMetaData"] == "<meta/>"


async def test_join_and_unjoin(recorder: _RecordingSoap) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.join("RINCON_OTHER")
    assert recorder.calls[0][3]["CurrentURI"] == "x-rincon:RINCON_OTHER"

    await client.unjoin()
    assert recorder.calls[1][2] == "BecomeCoordinatorOfStandaloneGroup"


async def test_join_strips_uuid_prefix_from_string_source(
    recorder: _RecordingSoap,
) -> None:
    client = SpeakerClient("192.168.1.10")

    await client.join("uuid:RINCON_OTHER")

    assert recorder.calls[0][3]["CurrentURI"] == "x-rincon:RINCON_OTHER"


async def test_get_zone_group_state_and_room_name(recorder: _RecordingSoap) -> None:
    recorder._responses["GetZoneGroupState"] = {"ZoneGroupState": "<state/>"}
    recorder._responses["GetZoneAttributes"] = {"CurrentZoneName": "Kitchen"}
    client = SpeakerClient("192.168.1.10")

    assert await client.get_zone_group_state() == "<state/>"
    assert await client.get_room_name() == "Kitchen"
    assert [call[:3] for call in recorder.calls] == [
        (
            "http://192.168.1.10:1400/ZoneGroupTopology/Control",
            "urn:schemas-upnp-org:service:ZoneGroupTopology:1",
            "GetZoneGroupState",
        ),
        (
            "http://192.168.1.10:1400/DeviceProperties/Control",
            "urn:schemas-upnp-org:service:DeviceProperties:1",
            "GetZoneAttributes",
        ),
    ]


async def test_duck_sends_player_volume_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {}

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.duck(5000)

    assert calls[0][0] == {
        "namespace": "playerVolume:1",
        "command": "duck",
        "playerId": "RINCON_1",
    }
    assert calls[0][1] == {"durationMillis": 5000}


async def test_duck_omits_duration_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {}

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.duck()

    assert calls[0][1] == {}


@pytest.mark.parametrize("duration", [0, -1, 60_001])
async def test_duck_rejects_out_of_range_duration(duration: int) -> None:
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    with pytest.raises(ValueError):
        await client.duck(duration)


async def test_unduck_sends_player_volume_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    async def send_command(
        self: object, *args: object, **kwargs: object
    ) -> dict[str, object]:
        calls.append((*args, kwargs))
        return {}

    monkeypatch.setattr(AudioClipWebSocket, "send_command", send_command)
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.unduck()

    assert calls[0][0] == {
        "namespace": "playerVolume:1",
        "command": "unduck",
        "playerId": "RINCON_1",
    }
    assert calls[0][1] == {}


async def test_now_playing_fetches_transport_and_position_concurrently(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = {
        name: asyncio.Event() for name in ("GetTransportInfo", "GetPositionInfo")
    }

    async def player(http, endpoint, service, action, args):
        started[action].set()
        await asyncio.gather(*(event.wait() for event in started.values()))
        if action == "GetTransportInfo":
            return {"CurrentTransportState": "PLAYING"}
        return {"TrackURI": "x-sonos:1", "RelTime": "0:01:00"}

    monkeypatch.setattr(client_module, "soap_call", player)
    async with SpeakerClient("192.168.1.10") as client:
        playback = await asyncio.wait_for(client.now_playing(), timeout=1.0)
    assert playback.state == "PLAYING"
    assert playback.relative_time == "0:01:00"
    assert playback.track is not None
    assert playback.track.uri == "x-sonos:1"


@pytest.mark.parametrize("cancel_call", [False, True])
async def test_now_playing_cleans_up_requests_on_failure_or_cancellation(
    monkeypatch: pytest.MonkeyPatch, cancel_call: bool
) -> None:
    position_started = asyncio.Event()
    position_stopped = asyncio.Event()
    failure = NetworkError("transport unavailable")

    async def player(http, endpoint, service, action, args):
        if action == "GetTransportInfo":
            await position_started.wait()
            if not cancel_call:
                raise failure
            await asyncio.Event().wait()
        position_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            position_stopped.set()

    monkeypatch.setattr(client_module, "soap_call", player)
    async with SpeakerClient("192.168.1.10") as client:
        pending = asyncio.create_task(client.now_playing())
        try:
            await asyncio.wait_for(position_started.wait(), timeout=1.0)
            if cancel_call:
                pending.cancel()
            with pytest.raises(
                asyncio.CancelledError if cancel_call else NetworkError
            ) as error:
                await asyncio.wait_for(pending, timeout=1.0)
            if not cancel_call:
                assert error.value is failure
            assert position_stopped.is_set()
        finally:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize(
    ("repeat", "expected_mode"),
    [
        (RepeatMode.OFF, "SHUFFLE_NOREPEAT"),
        (RepeatMode.ONE, "SHUFFLE_REPEAT_ONE"),
        (RepeatMode.ALL, "SHUFFLE"),
    ],
)
async def test_set_repeat_accepts_shared_enum_and_preserves_shuffle(
    recorder: _RecordingSoap, repeat: RepeatMode, expected_mode: str
) -> None:
    recorder._responses["GetTransportSettings"] = {"PlayMode": "SHUFFLE_NOREPEAT"}
    client = SpeakerClient("192.168.1.10")
    assert await client.set_repeat(repeat) == expected_mode
    assert recorder.calls[-1][3]["NewPlayMode"] == expected_mode


@pytest.mark.parametrize("operation", ["soap", "clip", "watch", "context"])
async def test_closed_client_rejects_further_use(operation: str) -> None:
    client = SpeakerClient("192.168.1.10", uid="known-player")
    assert not client.is_closed
    await client.close()
    await client.close()
    assert client.is_closed
    with pytest.raises(RuntimeError, match="client is closed"):
        match operation:
            case "soap":
                await client.pause()
            case "clip":
                await client.play_audio_clip(options=_CLIP_OPTIONS)
            case "watch":
                await anext(client.watch())
            case "context":
                async with client:
                    pass


async def test_close_releases_http_and_clip_server_if_websocket_close_fails(
    monkeypatch: pytest.MonkeyPatch, owned_http_clients: list[httpx2.AsyncClient]
) -> None:
    closed: list[str] = []

    class Server:
        def close(self) -> None:
            closed.append("server")

    async def close(self: object) -> None:
        raise RuntimeError("websocket close failed")

    monkeypatch.setattr(AudioClipWebSocket, "close", close)
    monkeypatch.setattr(
        AudioClipWebSocket, "subscribe_audio_clips", AsyncMock(return_value=None)
    )
    monkeypatch.setattr(player_module, "AudioClipServer", Server)

    client = SpeakerClient("192.168.1.10", uid="RINCON_1")
    await client.prepare_audio()
    with pytest.raises(RuntimeError, match="websocket close failed"):
        await client.close()

    assert closed == ["server"]
    assert client.is_closed
    assert all(http.is_closed for http in owned_http_clients)
    await client.close()


@pytest.mark.parametrize("kind", ["uri", "favorite", "radio"])
async def test_open_next_enqueues_without_replacing_current_playback(
    recorder: _RecordingSoap, kind: str
) -> None:
    recorder._responses["AddURIToQueue"] = {"FirstTrackNumberEnqueued": "7"}
    value = (
        Favorite(title="Jazz", uri="http://example.test/jazz", metadata="<meta/>")
        if kind == "favorite"
        else "http://example.test/jazz"
    )
    client = SpeakerClient("192.168.1.10")
    position = await client.open(value, next_=True, radio=kind == "radio", title="Jazz")
    assert position == 7
    assert [call[2] for call in recorder.calls] == ["AddURIToQueue"]
    args = recorder.calls[0][3]
    assert args["EnqueueAsNext"] == "1"
    if kind == "favorite":
        assert args["EnqueuedURIMetaData"] == "<meta/>"
    elif kind == "radio":
        assert args["EnqueuedURI"] == "x-rincon-mp3radio://example.test/jazz"
        assert "Jazz" in str(args["EnqueuedURIMetaData"])
    else:
        assert args["EnqueuedURI"] == value
        assert args["EnqueuedURIMetaData"] == ""


async def test_prepare_audio_reuses_identity_subscription_and_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Server:
        closed = False

        def close(self) -> None:
            self.closed = True

    server = Server()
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
        closed_early = server.closed

    connect.assert_awaited_once()
    connection.send.assert_awaited_once()
    header, _ = json.loads(connection.send.await_args.args[0])
    assert header["command"] == "subscribe" and header["playerId"] == "known"
    factory.assert_called_once()
    assert not closed_early
    assert server.closed


async def test_play_mode_is_typed_in_both_directions(recorder: _RecordingSoap) -> None:
    recorder._responses["GetTransportSettings"] = {"PlayMode": "SHUFFLE"}
    client = SpeakerClient("192.168.1.10")

    assert await client.get_play_mode() is PlayMode.SHUFFLE
    await client.set_play_mode("repeat_all")

    assert recorder.calls[-1][3]["NewPlayMode"] == "REPEAT_ALL"
    with pytest.raises(ValueError, match="PlayMode"):
        await client.set_play_mode("bogus")


async def test_get_play_mode_rejects_an_unknown_mode(recorder: _RecordingSoap) -> None:
    recorder._responses["GetTransportSettings"] = {"PlayMode": "BOGUS"}
    client = SpeakerClient("192.168.1.10")

    with pytest.raises(LocalAPIError, match="BOGUS"):
        await client.get_play_mode()


@pytest.mark.parametrize("next_", [False, True])
async def test_favorite_without_audio_never_reaches_the_player(
    recorder: _RecordingSoap, next_: bool
) -> None:
    client = SpeakerClient("192.168.1.10")

    with pytest.raises(UnsupportedFeatureError, match="shortcut"):
        await client.open(Favorite(title="Podcasts", uri=""), next_=next_)

    assert recorder.calls == []


@pytest.mark.parametrize(
    "uri",
    [
        "x-rincon-cpcontainer:1",
        "x-rincon-playlist:RINCON_1#A:ALBUM/Album",
        "file:///jffs/settings/savedqueues.rsq#1",
    ],
)
async def test_open_favorite_plays_containers_from_the_queue(
    recorder: _RecordingSoap, uri: str
) -> None:
    recorder._responses["AddURIToQueue"] = {"FirstTrackNumberEnqueued": "3"}
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    await client.open_favorite(Favorite(title="Mix", uri=uri, metadata="<meta/>"))

    assert [call[2] for call in recorder.calls] == [
        "AddURIToQueue",
        "SetAVTransportURI",
        "Seek",
        "Play",
    ]
    assert recorder.calls[0][3]["EnqueuedURIMetaData"] == "<meta/>"
    assert recorder.calls[2][3]["Target"] == "3"


async def test_play_audio_clip_rejects_a_malformed_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        AudioClipWebSocket, "send_command", AsyncMock(return_value={"id": "clip-1"})
    )
    client = SpeakerClient("192.168.1.10", uid="RINCON_1")

    with pytest.raises(LocalAPIError, match="invalid audio clip"):
        await client.play_audio_clip(options=_CLIP_OPTIONS)


def test_room_name_is_known_without_asking_the_player() -> None:
    speaker = SpeakerInfo(ip="192.168.1.10", room_name="Kitchen")

    assert SpeakerClient.from_speaker(speaker).room_name == "Kitchen"
    assert SpeakerClient("192.168.1.10").room_name == ""
