import asyncio
from collections.abc import Awaitable, Callable

from .media import _HostedAudio
from .models import AudioClip
from .server import AudioClipServer
from .websocket import AudioClipWebSocket


class HostedAudioClip:
    def __init__(
        self,
        clip: AudioClip,
        *,
        hosted: _HostedAudio,
        server: AudioClipServer,
        token: str,
        websocket: AudioClipWebSocket,
        cancel: Callable[[str], Awaitable[None]],
    ) -> None:
        self._clip = clip
        self._hosted = hosted
        self._server = server
        self._token = token
        self._websocket = websocket
        self._cancel = cancel

    @property
    def clip(self) -> AudioClip:
        return self._clip

    @property
    def id(self) -> str:
        return self._clip.id

    @property
    def fetched(self) -> bool:
        return self._hosted.fetched

    async def wait_until_fetched(self, *, timeout_seconds: float | None = None) -> None:
        async with asyncio.timeout(timeout_seconds):
            await self._hosted.wait_until_fetched()

    async def wait_until_finished(
        self, *, timeout_seconds: float | None = None
    ) -> AudioClip:
        self._clip = await self._websocket.wait_for_audio_clip(
            self.id, timeout_seconds=timeout_seconds
        )
        self._server.remove(self._token)
        return self._clip

    async def cancel(self) -> None:
        await self._cancel(self.id)

    def close(self) -> None:
        self._server.remove(self._token)
