import asyncio
from collections.abc import AsyncIterable, Awaitable, Callable

from sonosify.errors import InvalidArgumentError, LifecycleError

from .media import StreamedAudio
from .models import AudioClip, AudioClipTiming, has_finished
from .server import AudioClipServer
from .timing import ClipPlayback
from .websocket import AudioClipWebSocket


class AudioClipStream:
    def __init__(
        self,
        *,
        streamed: StreamedAudio,
        server: AudioClipServer,
        token: str,
        websocket: AudioClipWebSocket,
        load: Callable[[], Awaitable[AudioClip]],
        cancel: Callable[[str], Awaitable[None]],
        prebuffer_bytes: int,
    ) -> None:
        self._streamed = streamed
        self._server = server
        self._token = token
        self._websocket = websocket
        self._load = load
        self._cancel = cancel
        self._prebuffer_bytes = prebuffer_bytes
        self._prefix: list[bytes] = []
        self._written_bytes = 0
        self._clip: AudioClip | None = None
        self._playback: ClipPlayback
        self._loaded = asyncio.Event()
        self._ended = False
        self._aborted = False
        self._closed = False
        self._lock = asyncio.Lock()

    @property
    def clip(self) -> AudioClip:
        if self._clip is None:
            raise LifecycleError("audio clip has not been loaded yet")
        return self._clip

    @property
    def id(self) -> str:
        return self.clip.id

    @property
    def fetched(self) -> bool:
        return self._streamed.requested

    @property
    def timing(self) -> AudioClipTiming:
        requested_at = self._streamed.requested_at
        if not self._loaded.is_set():
            return AudioClipTiming(requested_at=requested_at)
        return self._playback.timing(requested_at)

    async def write(self, data: bytes) -> None:
        if not data:
            return
        async with self._lock:
            self._ensure_writable()
            if self._clip is None:
                self._prefix.append(data)
                self._written_bytes += len(data)
                if self._written_bytes < self._prebuffer_bytes:
                    return
                await self._start()
                return
            await self._streamed.put(data)

    async def end(self) -> None:
        async with self._lock:
            self._ensure_writable()
            if self._written_bytes == 0:
                raise InvalidArgumentError("audio clip stream must not be empty")
            if self._clip is None:
                await self._start()
            await self._streamed.finish()
            self._ended = True

    async def abort(self) -> None:
        self._streamed.close()
        async with self._lock:
            if self._aborted:
                return
            self._aborted = True
            self._prefix.clear()
            self._server.remove(self._token)
            if self._clip is not None:
                await asyncio.shield(self._cancel(self._clip.id))

    async def wait_until_fetched(self, *, timeout_seconds: float | None = None) -> None:
        async with asyncio.timeout(timeout_seconds):
            await self._streamed.wait_until_requested()

    async def wait_until_active(
        self, *, timeout_seconds: float | None = None
    ) -> float | None:
        activation = self._wait_for_activation(timeout_seconds)
        return await self._streamed.run_while_available(activation)

    async def wait_until_finished(
        self, *, timeout_seconds: float | None = None
    ) -> AudioClip:
        clip = self.clip
        if not has_finished(clip):
            finished = self._playback.wait_until_finished(
                timeout_seconds=timeout_seconds
            )
            clip = await self._streamed.run_while_available(finished)
            self._clip = clip
        self._server.remove(self._token)
        return clip

    def close(self) -> None:
        self._closed = True
        self._prefix.clear()
        self._streamed.close()
        self._server.remove(self._token)

    async def _wait_for_activation(self, timeout_seconds: float | None) -> float | None:
        async with asyncio.timeout(timeout_seconds):
            await self._loaded.wait()
            return await self._playback.wait_until_active()

    async def _wait_for_loaded_clip(self) -> AudioClip:
        await self._loaded.wait()
        return await self.wait_until_finished()

    async def _start(self) -> None:
        try:
            prefix = b"".join(self._prefix)
            self._prefix.clear()
            await self._streamed.put(prefix)
            self._clip = await self._load()
            self._playback = self._websocket.playback(self._clip.id)
            self._loaded.set()
        except BaseException:
            self._prefix.clear()
            self._server.remove(self._token)
            raise

    def _ensure_writable(self) -> None:
        if self._aborted:
            raise LifecycleError("audio clip stream was aborted")
        if self._closed:
            raise LifecycleError("audio clip stream was closed")
        if self._ended:
            raise LifecycleError("audio clip stream has ended")


async def play_pcm_through(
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
        await header_write
        await stream.write(chunk)
        written += len(chunk)
    if not written:
        raise InvalidArgumentError("PCM stream must not be empty")
    if written % frame_size:
        raise InvalidArgumentError("PCM stream ended with an incomplete frame")
    await stream.end()
