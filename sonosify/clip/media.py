import asyncio
import concurrent.futures
import threading
from collections.abc import Awaitable, Iterator

from ..errors import NetworkError
from .models import ClipContentType

_STREAM_QUEUE_SIZE = 32
_QUEUE_POLL_SECONDS = 0.25
# An empty chunk is also the terminator of an HTTP chunked body.
_STREAM_END = b""


class _HostedAudio:
    def __init__(self, audio: bytes, content_type: ClipContentType) -> None:
        self.audio = audio
        self.content_type = content_type
        self._loop = asyncio.get_running_loop()
        self._fetched = asyncio.Event()

    @property
    def fetched(self) -> bool:
        return self._fetched.is_set()

    async def wait_until_fetched(self) -> None:
        await self._fetched.wait()

    def mark_fetched(self) -> None:
        """Callable from the HTTP server's threads."""
        self._loop.call_soon_threadsafe(self._fetched.set)


class _StreamedAudio:
    """Bounded hand-off from the event loop to one HTTP server thread."""

    def __init__(self, content_type: ClipContentType) -> None:
        self.content_type = content_type
        self._loop = asyncio.get_running_loop()
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=_STREAM_QUEUE_SIZE)
        self._requested = asyncio.Event()
        self._unavailable = asyncio.Event()
        self._disconnected = threading.Event()
        self._closed = threading.Event()
        self._claim_lock = threading.Lock()
        self._claimed = False

    @property
    def requested(self) -> bool:
        return self._requested.is_set()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    async def put(self, chunk: bytes) -> None:
        self._ensure_available()
        try:
            self._queue.put_nowait(chunk)
        except asyncio.QueueFull:
            await self.run_while_available(self._queue.put(chunk))
            # Losing the player can free queue space for a chunk nobody will read.
            self._ensure_available()

    async def finish(self) -> None:
        await self.put(_STREAM_END)

    async def wait_until_requested(self) -> None:
        await self.run_while_available(self._requested.wait())

    async def run_while_available[T](self, operation: Awaitable[T]) -> T:
        """Await ``operation``, failing once the audio can no longer be served."""
        pending = asyncio.ensure_future(operation)
        unavailable = asyncio.create_task(self._unavailable.wait())
        try:
            done, _ = await asyncio.wait(
                {pending, unavailable}, return_when=asyncio.FIRST_COMPLETED
            )
            if pending in done:
                return pending.result()
            raise self._unavailable_error()
        finally:
            pending.cancel()
            unavailable.cancel()
            await asyncio.gather(pending, unavailable, return_exceptions=True)

    def close(self) -> None:
        self._closed.set()
        self._loop.call_soon_threadsafe(self._unavailable.set)

    def claim(self) -> bool:
        """Reserve the stream for one HTTP request; later requests get False."""
        with self._claim_lock:
            available = not self._claimed
            self._claimed = True
        return available

    def mark_requested(self) -> None:
        """Callable from the HTTP server's threads."""
        self._loop.call_soon_threadsafe(self._requested.set)

    def mark_disconnected(self) -> None:
        """Callable from the HTTP server's threads."""
        self._disconnected.set()
        self._loop.call_soon_threadsafe(self._unavailable.set)

    def iter_chunks(self) -> Iterator[bytes]:
        """Yield queued chunks, the empty end marker included, to an HTTP thread.

        Polls so a closed stream releases its thread even while no chunk arrives.
        """
        pending: concurrent.futures.Future[bytes] | None = None
        try:
            while not self._closed.is_set():
                if pending is None:
                    pending = asyncio.run_coroutine_threadsafe(
                        self._queue.get(), self._loop
                    )
                try:
                    chunk = pending.result(timeout=_QUEUE_POLL_SECONDS)
                except TimeoutError:
                    continue
                pending = None
                yield chunk
                if chunk == _STREAM_END:
                    return
        finally:
            if pending is not None:
                pending.cancel()

    def _ensure_available(self) -> None:
        if self._disconnected.is_set() or self._closed.is_set():
            raise self._unavailable_error()

    def _unavailable_error(self) -> NetworkError:
        if self._disconnected.is_set():
            return NetworkError("Sonos player disconnected from audio clip stream")
        return NetworkError("audio clip stream was closed")
