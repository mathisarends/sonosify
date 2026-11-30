import asyncio
import contextlib
import functools
import math
from collections.abc import AsyncIterable, Awaitable, Callable
from urllib.parse import urlparse

from pydantic import ValidationError

from ..errors import LocalAPIError
from ..network import _local_ip_for
from ..protocol import _ControlNamespace
from .hosted import HostedAudioClip
from .media import _HostedAudio, _StreamedAudio
from .models import AudioClip, AudioClipOptions, ClipContentType
from .server import AudioClipServer
from .stream import AudioClipStream
from .wav import streaming_wav_header
from .websocket import AudioClipWebSocket


class _AudioClipPlayer:
    """Plays clips on one device and hosts the audio that device fetches."""

    def __init__(
        self,
        ip: str,
        *,
        websocket: AudioClipWebSocket,
        resolve_player_id: Callable[[], Awaitable[str]],
    ) -> None:
        self._ip = ip
        self._websocket = websocket
        self._resolve_player_id = resolve_player_id
        self._server: AudioClipServer | None = None
        self._lock = asyncio.Lock()
        self._closed = False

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
                raise ValueError("stream_url must be an absolute HTTP(S) URL")
            payload["streamUrl"] = stream_url
        if http_authorization is not None:
            if len(http_authorization.encode()) > 512:
                raise ValueError("http_authorization must contain at most 512 bytes")
            payload["httpAuthorization"] = http_authorization
        result = await self._send("loadAudioClip", payload)
        try:
            return AudioClip.model_validate(result)
        except ValidationError as exc:
            raise LocalAPIError("player returned an invalid audio clip") from exc

    async def play_data(
        self,
        audio: bytes,
        *,
        options: AudioClipOptions,
        content_type: ClipContentType,
        local_host: str | None,
    ) -> HostedAudioClip:
        if not audio:
            raise ValueError("audio clip data must not be empty")
        content_type = ClipContentType(content_type)

        await self.prepare()
        server = self._ensure_server()
        base_url = self._base_url(server, local_host)
        hosted = _HostedAudio(audio, content_type)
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
            raise ValueError("prebuffer_bytes must not be negative")

        await self.prepare()
        server = self._ensure_server()
        base_url = self._base_url(server, local_host)
        streamed = _StreamedAudio(content_type)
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
            raise ValueError("prebuffer_seconds must be finite and non-negative")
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
                return await _play_pcm(
                    stream, chunks, header=header, frame_size=frame_size
                )
            except BaseException:
                # Keep the producer error if cancellation on the player also fails.
                with contextlib.suppress(Exception):
                    await stream.abort()
                raise
            finally:
                stream.close()

    async def cancel(self, clip_id: str) -> None:
        if not clip_id:
            raise ValueError("clip_id must not be empty")
        await self._send("cancelAudioClip", {"id": clip_id})

    async def close(self) -> None:
        # The lock lets an in-flight prepare() finish first, so it can neither
        # reopen the WebSocket nor leave a server behind once the owner is closed.
        async with self._lock:
            self._closed = True
            server, self._server = self._server, None
        if server is not None:
            await asyncio.to_thread(server.close)

    async def _send(
        self, command: str, options: dict[str, object]
    ) -> dict[str, object]:
        player_id = await self._resolve_player_id()
        return await self._websocket.send_command(
            {
                "namespace": _ControlNamespace.AUDIO_CLIP,
                "command": command,
                "playerId": player_id,
            },
            options,
        )

    def _ensure_server(self) -> AudioClipServer:
        if self._closed:
            raise RuntimeError("speaker client is closed")
        if self._server is None:
            self._server = AudioClipServer()
        return self._server

    def _base_url(self, server: AudioClipServer, local_host: str | None) -> str:
        host = _local_ip_for(self._ip) if local_host is None else local_host
        return f"http://{host}:{server.port}"


async def _play_pcm(
    stream: AudioClipStream,
    chunks: AsyncIterable[bytes],
    *,
    header: bytes,
    frame_size: int,
) -> AudioClip:
    header_write = asyncio.create_task(stream.write(header))
    producer = asyncio.create_task(
        _write_pcm(stream, chunks, header_write=header_write, frame_size=frame_size)
    )
    finished = asyncio.create_task(stream._wait_for_loaded_clip())
    try:
        await header_write
        done, _ = await asyncio.wait(
            (producer, finished), return_when=asyncio.FIRST_COMPLETED
        )
        if finished in done:
            return finished.result()
        await producer
        return await finished
    finally:
        for task in (producer, finished, header_write):
            task.cancel()
        await asyncio.gather(producer, finished, header_write, return_exceptions=True)


async def _write_pcm(
    stream: AudioClipStream,
    chunks: AsyncIterable[bytes],
    *,
    header_write: asyncio.Task[None],
    frame_size: int,
) -> None:
    written = 0
    async for chunk in chunks:
        # The first chunk can be generated while the player acknowledges the header.
        await header_write
        await stream.write(chunk)
        written += len(chunk)
    if not written:
        raise ValueError("PCM stream must not be empty")
    if written % frame_size:
        raise ValueError("PCM stream ended with an incomplete frame")
    await stream.end()
