import asyncio

from .models import AudioClip, AudioClipTiming, ClipStatus, has_finished


class ClipPlayback:
    def __init__(self) -> None:
        self._active_at: float | None = None
        self._finished_at: float | None = None
        self._terminal: AudioClip | None = None
        self._error: Exception | None = None
        self._active_or_finished = asyncio.Event()
        self._finished = asyncio.Event()

    def timing(self, requested_at: float | None) -> AudioClipTiming:
        return AudioClipTiming(
            requested_at=requested_at,
            active_at=self._active_at,
            finished_at=self._finished_at,
        )

    def observe(self, clip: AudioClip, observed_at: float) -> None:
        if self._finished.is_set():
            return
        if clip.status is ClipStatus.ACTIVE and self._active_at is None:
            self._active_at = observed_at
            self._active_or_finished.set()
        elif has_finished(clip):
            self._terminal = clip
            self._finished_at = observed_at
            self._active_or_finished.set()
            self._finished.set()

    def fail(self, error: Exception) -> None:
        if not self._finished.is_set():
            self._error = error
            self._active_or_finished.set()
            self._finished.set()

    async def wait_until_active(self) -> float | None:
        await self._active_or_finished.wait()
        if self._active_at is None and self._error is not None:
            raise self._error
        return self._active_at

    async def wait_until_finished(
        self, *, timeout_seconds: float | None = None
    ) -> AudioClip:
        async with asyncio.timeout(timeout_seconds):
            await self._finished.wait()
        if self._error is not None:
            raise self._error
        assert self._terminal is not None
        return self._terminal
