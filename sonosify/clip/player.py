import asyncio
import contextlib
import functools
import math
from collections.abc import AsyncIterable, Awaitable, Callable
from urllib.parse import urlparse

from pydantic import ValidationError

from sonosify.errors import (
    InvalidArgumentError,
    LifecycleError,
    LocalAPIError,
    SonosifyError,
)
from sonosify.network import local_ip_for
from sonosify.protocol import ControlCommand, ControlNamespace, duck_options

from .hosted import HostedAudioClip
from .media import HostedAudio, StreamedAudio
from .models import AudioClip, AudioClipOptions, ClipContentType
from .server import AudioClipServer
from .stream import AudioClipStream, play_pcm_through
from .wav import streaming_wav_header
from .websocket import AudioClipWebSocket


class AudioClipPlayer:
    def __init__(
        self,
        ip: str,
        *,
        timeout_seconds: float,
        resolve_player_id: Callable[[], Awaitable[str]],
    ) -> None:
        self._ip = ip
        self._websocket = AudioClipWebSocket(ip, timeout_seconds=timeout_seconds)
        self._resolve_player_id = resolve_player_id
        self._server: AudioClipServer | None = None
        self._lock = asyncio.Lock()
        self._closed = False

    async def play_data(
        self,
        audio: bytes,
        *,
        options: AudioClipOptions,
        content_type: ClipContentType,
        local_host: str | None,
    ) -> HostedAudioClip:
        if not audio:
            raise InvalidArgumentError("audio clip data must not be empty")
        content_type = ClipContentType(content_type)

        await self.prepare()
        server = self._ensure_server()
        base_url = self._base_url(server, local_host)
        hosted = HostedAudio(audio, content_type)
        token = server.add(hosted)
        try:
            clip = await self.play(f"{base_url}/{token}", options=options)
        except BaseException:
            server.remove(token)
            raise
        return HostedAudioClip(
            clip,
            hosted=hosted,
            server=server,
            token=token,
            websocket=self._websocket,
            cancel=self.cancel,
        )

    async def play_pcm(
        self,
        chunks: AsyncIterable[bytes],
        *,
        options: AudioClipOptions,
        sample_rate: int,
        channels: int,
        sample_width: int,
        prebuffer_seconds: float,
        timeout_seconds: float | None,
        local_host: str | None,
    ) -> AudioClip:
        header = streaming_wav_header(sample_rate, channels, sample_width)
        if not math.isfinite(prebuffer_seconds) or prebuffer_seconds < 0:
            raise InvalidArgumentError(
                "prebuffer_seconds must be finite and non-negative"
            )
        frame_size = channels * sample_width
        prebuffer_bytes = (
            len(header) + math.ceil(prebuffer_seconds * sample_rate) * frame_size
            if prebuffer_seconds
            else 0
        )
        async with asyncio.timeout(timeout_seconds):
            stream = await self.stream(
                options=options,
                content_type=ClipContentType.WAV,
                prebuffer_bytes=prebuffer_bytes,
                local_host=local_host,
            )
            try:
                return await play_pcm_through(
                    stream, chunks, header=header, frame_size=frame_size
                )
            except BaseException:
                with contextlib.suppress(SonosifyError):
                    await stream.abort()
                raise
            finally:
                stream.close()

    async def stream(
        self,
        *,
        options: AudioClipOptions,
        content_type: ClipContentType,
        prebuffer_bytes: int,
        local_host: str | None,
    ) -> AudioClipStream:
        content_type = ClipContentType(content_type)
        if prebuffer_bytes < 0:
            raise InvalidArgumentError("prebuffer_bytes must not be negative")

        await self.prepare()
        server = self._ensure_server()
        base_url = self._base_url(server, local_host)
        streamed = StreamedAudio(content_type)
        token = server.add(streamed)
        return AudioClipStream(
            streamed=streamed,
            server=server,
            token=token,
            websocket=self._websocket,
            load=functools.partial(self.play, f"{base_url}/{token}", options=options),
            cancel=self.cancel,
            prebuffer_bytes=prebuffer_bytes,
        )

    async def prepare(self) -> None:
        async with self._lock:
            player_id = await self._resolve_player_id()
            await self._websocket.subscribe_audio_clips(player_id)
            self._ensure_server()

    async def play(
        self,
        stream_url: str | None = None,
        *,
        options: AudioClipOptions,
        http_authorization: str | None = None,
    ) -> AudioClip:
        payload = options.model_dump(mode="json", by_alias=True, exclude_none=True)
        if stream_url is not None:
            parsed = urlparse(stream_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise InvalidArgumentError("stream_url must be an absolute HTTP(S) URL")
            payload["streamUrl"] = stream_url
        if http_authorization is not None:
            if len(http_authorization.encode()) > 512:
                raise InvalidArgumentError(
                    "http_authorization must contain at most 512 bytes"
                )
            payload["httpAuthorization"] = http_authorization
        command = await self._command("loadAudioClip")
        result = await self._websocket.send_command(
            command.model_dump(by_alias=True), payload
        )
        try:
            return AudioClip.model_validate(result)
        except ValidationError as exc:
            raise LocalAPIError("player returned an invalid audio clip") from exc

    async def cancel(self, clip_id: str) -> None:
        if not clip_id:
            raise InvalidArgumentError("clip_id must not be empty")
        command = await self._command("cancelAudioClip")
        await self._websocket.send_command(
            command.model_dump(by_alias=True), {"id": clip_id}
        )

    async def duck(self, duration_millis: int | None) -> None:
        options = duck_options(duration_millis)
        command = await self._command("duck", ControlNamespace.PLAYER_VOLUME)
        await self._websocket.send_command(command.model_dump(by_alias=True), options)

    async def unduck(self) -> None:
        command = await self._command("unduck", ControlNamespace.PLAYER_VOLUME)
        await self._websocket.send_command(command.model_dump(by_alias=True), {})

    async def close(self) -> None:
        try:
            async with self._lock:
                self._closed = True
                server, self._server = self._server, None
            if server is not None:
                await asyncio.to_thread(server.close)
        finally:
            await self._websocket.close()

    async def _command(
        self, name: str, namespace: ControlNamespace = ControlNamespace.AUDIO_CLIP
    ) -> ControlCommand:
        player_id = await self._resolve_player_id()
        return ControlCommand(namespace=namespace, command=name, player_id=player_id)

    def _ensure_server(self) -> AudioClipServer:
        if self._closed:
            raise LifecycleError("speaker client is closed")
        if self._server is None:
            self._server = AudioClipServer()
        return self._server

    def _base_url(self, server: AudioClipServer, local_host: str | None) -> str:
        host = local_ip_for(self._ip) if local_host is None else local_host
        return f"http://{host}:{server.port}"
