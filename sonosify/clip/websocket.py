import asyncio
import json
import ssl
from collections.abc import Mapping
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, ValidationError
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException
from websockets.protocol import State
from websockets.typing import Subprotocol

from ..errors import LocalAPIError, NetworkError
from ..protocol import _ControlNamespace
from .models import AudioClip

# The LAN handshake requires this header but doesn't authenticate its value.
# This recognizable UUID-shaped placeholder is not a credential or secret.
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
        self._command_lock = asyncio.Lock()
        self._subscription_player: str | None = None
        self._audio_clip_subscribed = False
        self._clip_states: dict[str, AudioClip] = {}
        self._clip_waiters: dict[str, set[asyncio.Future[AudioClip]]] = {}

    async def send_command(
        self,
        command: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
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

    async def wait_for_audio_clip(
        self, clip_id: str, *, timeout_seconds: float | None = None
    ) -> AudioClip:
        async with asyncio.timeout(timeout_seconds):
            while True:
                current = self._clip_states.get(clip_id)
                if current is not None and current._is_terminal:
                    return current

                if self._connection_error is not None:
                    raise self._connection_error

                waiter: asyncio.Future[AudioClip] = (
                    asyncio.get_running_loop().create_future()
                )
                self._clip_waiters.setdefault(clip_id, set()).add(waiter)
                try:
                    update = await waiter
                finally:
                    waiters = self._clip_waiters.get(clip_id)
                    if waiters is not None:
                        waiters.discard(waiter)
                        if not waiters:
                            self._clip_waiters.pop(clip_id, None)
                if update._is_terminal:
                    return update

    async def close(self) -> None:
        async with self._command_lock:
            self._subscription_player = None
            await self._discard()

    async def _subscribe(self, connection: ClientConnection, player_id: str) -> None:
        if self._audio_clip_subscribed and self._subscription_player == player_id:
            return
        await self._exchange(
            connection,
            {
                "namespace": _ControlNamespace.AUDIO_CLIP,
                "command": "subscribe",
                "playerId": player_id,
            },
        )
        self._audio_clip_subscribed = self._connection is connection

    async def _exchange(
        self,
        connection: ClientConnection,
        command: Mapping[str, Any],
        options: Mapping[str, Any] | None = None,
    ) -> _JsonObject:
        payload = json.dumps([dict(command), {} if options is None else dict(options)])
        loop = asyncio.get_running_loop()
        response: asyncio.Future[_JsonObject] = loop.create_future()
        self._pending_response = response
        try:
            async with asyncio.timeout(self._timeout_seconds):
                await connection.send(payload)
                return await response
        except asyncio.CancelledError:
            # Reconnect so a late reply cannot be mistaken for the next command.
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

    async def _open(self) -> ClientConnection:
        if self._connection is not None:
            if self._connection.state is State.OPEN:
                return self._connection
            await self._discard()

        uri = f"wss://{self._ip}:1443/websocket/api"
        ssl_context = ssl.create_default_context()
        # Players don't present certificates rooted in the host's public trust store.
        # The connection remains encrypted, but callers must trust the player on
        # the LAN.
        ssl_context.check_hostname = False
        ssl_context.verify_mode = ssl.CERT_NONE

        try:
            connection = await connect(
                uri,
                additional_headers={"X-Sonos-Api-Key": _API_KEY},
                subprotocols=[_SUBPROTOCOL],
                compression=None,
                open_timeout=self._timeout_seconds,
                close_timeout=self._timeout_seconds,
                proxy=None,
                ssl=ssl_context,
            )
        except (OSError, TimeoutError, WebSocketException) as exc:
            raise NetworkError(
                f"local Sonos WebSocket connection failed: {exc}"
            ) from exc

        self._connection = connection
        self._connection_error = None
        self._reader_task = asyncio.create_task(self._read_messages(connection))
        return connection

    async def _read_messages(self, connection: ClientConnection) -> None:
        error: Exception | None = None
        try:
            while True:
                raw_message = await connection.recv()
                header, body = _parse_message(raw_message)
                if header.success is not None:
                    self._resolve_response(header, body)
                else:
                    self._dispatch_event(header, body)
        except asyncio.CancelledError:
            raise
        except (OSError, WebSocketException) as exc:
            error = NetworkError(f"local Sonos WebSocket connection lost: {exc}")
        except Exception as exc:
            # Nobody awaits this task, so pending commands must receive the error.
            error = exc
        finally:
            if self._connection is connection:
                self._connection = None
                self._audio_clip_subscribed = False
            if error is not None:
                self._fail_pending(error)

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

    def _dispatch_event(self, header: _MessageHeader, body: _JsonObject) -> None:
        if header.type != "audioClipStatus":
            return
        values = body.get("audioClips")
        if not isinstance(values, list):
            return
        for raw_clip in values:
            try:
                clip = AudioClip.model_validate(raw_clip)
            except ValidationError:
                continue
            self._clip_states[clip.id] = clip
            if len(self._clip_states) > _MAX_CACHED_CLIP_STATES:
                self._clip_states.pop(next(iter(self._clip_states)))
            for waiter in self._clip_waiters.get(clip.id, ()):
                if not waiter.done():
                    waiter.set_result(clip)

    def _fail_pending(self, error: Exception) -> None:
        self._connection_error = error
        if self._pending_response is not None and not self._pending_response.done():
            self._pending_response.set_exception(error)
        for waiters in self._clip_waiters.values():
            for waiter in waiters:
                if not waiter.done():
                    waiter.set_exception(error)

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
