import asyncio
import json
import ssl
import time
from collections import deque
from collections.abc import Mapping
from typing import Any, cast
from weakref import WeakValueDictionary

from pydantic import BaseModel, ConfigDict, ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException
from websockets.protocol import State
from websockets.typing import Subprotocol

from sonosify.errors import LocalAPIError, NetworkError
from sonosify.protocol import ControlCommand, ControlNamespace

from .models import AudioClip
from .timing import ClipPlayback

_API_KEY = "123e4567-e89b-12d3-a456-426655440000"
_SUBPROTOCOL = Subprotocol("v1.api.smartspeaker.audio")
_MAX_CACHED_CLIP_STATES = 128

type _JsonObject = dict[str, Any]


class _MessageHeader(BaseModel):
    model_config = ConfigDict(extra="allow", strict=True)

    namespace: str | None = None
    type: str | None = None
    success: bool | None = None


class AudioClipWebSocket:
    def __init__(self, ip: str, *, timeout_seconds: float) -> None:
        self._ip = ip
        self._timeout_seconds = timeout_seconds
        self._connection: ClientConnection | None = None
        self._connection_error: Exception | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._pending_response: asyncio.Future[_JsonObject] | None = None
        self._loading_clip = False
        self._command_lock = asyncio.Lock()
        self._subscription_player: str | None = None
        self._audio_clip_subscribed = False
        self._playbacks: WeakValueDictionary[str, ClipPlayback] = WeakValueDictionary()
        self._recent_clips: deque[ClipPlayback] = deque(maxlen=_MAX_CACHED_CLIP_STATES)

    # smelt: ignore[typing/untyped-dict-return] -- Reply fields depend on the command and firmware.
    async def send_command(
        self,
        command: Mapping[str, Any],
        options: Mapping[str, Any] = {},
    ) -> dict[str, Any]:
        async with self._command_lock:
            connection = await self._open()
            if (
                command.get("command") == "loadAudioClip"
                and self._subscription_player is not None
            ):
                await self._subscribe(connection, self._subscription_player)
            return await self._exchange(connection, command, options)

    async def subscribe_audio_clips(self, player_id: str) -> None:
        async with self._command_lock:
            connection = await self._open()
            await self._subscribe(connection, player_id)
            self._subscription_player = player_id

    def playback(self, clip_id: str) -> ClipPlayback:
        playback = self._playbacks.get(clip_id)
        if playback is None:
            playback = ClipPlayback()
            self._playbacks[clip_id] = playback
            self._recent_clips.append(playback)
            if self._connection_error is not None:
                playback.fail(self._connection_error)
        return playback

    async def close(self) -> None:
        async with self._command_lock:
            self._subscription_player = None
            await self._discard()

    async def _subscribe(self, connection: ClientConnection, player_id: str) -> None:
        if self._audio_clip_subscribed and self._subscription_player == player_id:
            return
        subscribe = ControlCommand(
            namespace=ControlNamespace.AUDIO_CLIP,
            command="subscribe",
            player_id=player_id,
        )
        await self._exchange(connection, subscribe.model_dump(by_alias=True))
        self._audio_clip_subscribed = True

    # smelt: ignore[typing/untyped-dict-return] -- Reply fields depend on the command and firmware.
    async def _exchange(
        self,
        connection: ClientConnection,
        command: Mapping[str, Any],
        options: Mapping[str, Any] = {},
    ) -> _JsonObject:
        payload = json.dumps([dict(command), dict(options)])
        loop = asyncio.get_running_loop()
        response: asyncio.Future[_JsonObject] = loop.create_future()
        self._pending_response = response
        self._loading_clip = command.get("command") == "loadAudioClip"
        try:
            async with asyncio.timeout(self._timeout_seconds):
                await connection.send(payload)
                return await response
        except asyncio.CancelledError:
            response.cancel()
            await self._discard()
            raise
        except (OSError, TimeoutError, WebSocketException) as exc:
            response.cancel()
            await self._discard()
            raise NetworkError(f"local Sonos WebSocket request failed: {exc}") from exc
        finally:
            if self._pending_response is response:
                self._pending_response = None
                self._loading_clip = False

    async def _open(self) -> ClientConnection:
        if self._connection is not None:
            is_read = self._reader_task is not None and not self._reader_task.done()
            if is_read and self._connection.state is State.OPEN:
                return self._connection
            await self._discard()

        uri = f"wss://{self._ip}:1443/websocket/api"
        try:
            connection = await connect(
                uri,
                additional_headers={"X-Sonos-Api-Key": _API_KEY},
                subprotocols=[_SUBPROTOCOL],
                compression=None,
                open_timeout=self._timeout_seconds,
                close_timeout=self._timeout_seconds,
                proxy=None,
                ssl=_encrypted_but_unauthenticated(),
            )
        except (OSError, TimeoutError, WebSocketException) as exc:
            raise NetworkError(
                f"local Sonos WebSocket connection failed: {exc}"
            ) from exc

        self._connection = connection
        self._playbacks.clear()
        self._recent_clips.clear()
        self._connection_error = None
        self._reader_task = asyncio.create_task(self._read_messages(connection))
        return connection

    async def _read_messages(self, connection: ClientConnection) -> None:
        try:
            while True:
                raw_message = await connection.recv()
                observed_at = time.monotonic()
                header, body = _parse_message(raw_message)
                if header.success is not None:
                    if self._loading_clip and header.success and "status" in body:
                        self._observe_clip(body, observed_at)
                    self._resolve_response(header, body)
                elif header.type == "audioClipStatus":
                    self._dispatch_event(body, observed_at)
        except (OSError, WebSocketException) as exc:
            self._fail_pending(
                NetworkError(f"local Sonos WebSocket connection lost: {exc}")
            )
        except Exception as exc:  # noqa: BLE001 -- nobody awaits this task, so pending commands receive the error
            self._fail_pending(exc)

    def _resolve_response(self, header: _MessageHeader, body: _JsonObject) -> None:
        response = self._pending_response
        if response is None or response.done():
            return
        if header.success:
            response.set_result(body)
        else:
            response.set_exception(
                LocalAPIError.from_response(header.model_dump(exclude_none=True), body)
            )

    def _dispatch_event(self, body: _JsonObject, observed_at: float) -> None:
        values = body.get("audioClips")
        if isinstance(values, list):
            for raw_clip in values:
                self._observe_clip(raw_clip, observed_at)

    def _observe_clip(self, raw_clip: object, observed_at: float) -> None:
        try:
            clip = AudioClip.model_validate(raw_clip)
        except ValidationError:
            return
        self.playback(clip.id).observe(clip, observed_at)

    async def _discard(self) -> None:
        self._fail_pending(NetworkError("local Sonos WebSocket connection closed"))
        connection, self._connection = self._connection, None
        reader, self._reader_task = self._reader_task, None
        self._audio_clip_subscribed = False
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
        if connection is not None:
            await connection.close()

    def _fail_pending(self, error: Exception) -> None:
        self._connection_error = error
        if self._pending_response is not None and not self._pending_response.done():
            self._pending_response.set_exception(error)
        for playback in self._playbacks.values():
            playback.fail(error)


def _encrypted_but_unauthenticated() -> ssl.SSLContext:
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


# smelt: ignore[typing/untyped-dict-return] -- Body fields depend on the message type and firmware.
def _parse_message(raw_message: str | bytes) -> tuple[_MessageHeader, _JsonObject]:
    try:
        message = json.loads(raw_message)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LocalAPIError("player returned an invalid WebSocket response") from exc
    if not isinstance(message, list) or len(message) != 2:
        raise LocalAPIError("player returned an invalid WebSocket response")
    raw_header, body = message
    if not isinstance(body, dict):
        raise LocalAPIError("player returned an invalid WebSocket response")
    try:
        header = _MessageHeader.model_validate(raw_header)
    except ValidationError as exc:
        raise LocalAPIError("player returned an invalid WebSocket response") from exc
    return header, cast(_JsonObject, body)
