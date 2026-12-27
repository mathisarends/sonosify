import asyncio
import concurrent.futures
import threading
import time
from collections.abc import Awaitable, Iterator

from sonosify.errors import NetworkError

from .models import ClipContentType

_STREAM_QUEUE_SIZE = 32
_QUEUE_POLL_SECONDS = 0.25
_CHUNKED_BODY_END = b""


class _Audio:
    def __init__(self, content_type: ClipContentType) -> None:
        self.content_type = content_type
        self._loop = asyncio.get_running_loop()
        self._request_lock = threading.Lock()
        self._requested_at: float | None = None

    @property
    def requested_at(self) -> float | None:
        with self._request_lock:
            return self._requested_at

    def record_request_threadsafe(self) -> bool:
        with self._request_lock:
            if self._requested_at is not None:
                return False
            self._requested_at = time.monotonic()
            return True


class HostedAudio(_Audio):
    def __init__(self, audio: bytes, content_type: ClipContentType) -> None:
        super().__init__(content_type)
        self.audio = audio
        self._fetched = asyncio.Event()

    @property
    def fetched(self) -> bool:
        return self._fetched.is_set()

    async def wait_until_fetched(self) -> None:
        await self._fetched.wait()

    def mark_fetched_threadsafe(self) -> None:
        self._loop.call_soon_threadsafe(self._fetched.set)


class StreamedAudio(_Audio):
    def __init__(self, content_type: ClipContentType) -> None:
        super().__init__(content_type)
        self._queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=_STREAM_QUEUE_SIZE)
        self._requested = asyncio.Event()
        self._unavailable = asyncio.Event()
        self._disconnected = threading.Event()
        self._closed = threading.Event()

    @property
    def requested(self) -> bool:
        return self._requested.is_set()

    @property
    def closed(self) -> bool:
        return self._closed.is_set()

    async def finish(self) -> None:
        await self.put(_CHUNKED_BODY_END)

    async def put(self, chunk: bytes) -> None:
        self._ensure_available()
        try:
            self._queue.put_nowait(chunk)
        except asyncio.QueueFull:
            await self.run_while_available(self._queue.put(chunk))
            self._ensure_available()

    async def wait_until_requested(self) -> None:
        await self.run_while_available(self._requested.wait())

    async def run_while_available[T](self, operation: Awaitable[T]) -> T:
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

    def mark_headers_sent_threadsafe(self) -> None:
        self._loop.call_soon_threadsafe(self._requested.set)

    def mark_disconnected_threadsafe(self) -> None:
        self._disconnected.set()
        self._loop.call_soon_threadsafe(self._unavailable.set)

    def iter_chunks(self) -> Iterator[bytes]:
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
                if chunk == _CHUNKED_BODY_END:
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
