from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from typing import Self
from xml.etree import ElementTree

import httpx2

from .clip import (
    AudioClip,
    AudioClipOptions,
    AudioClipStream,
    ClipContentType,
    HostedAudioClip,
)
from .clip.player import _AudioClipPlayer
from .clip.websocket import AudioClipWebSocket
from .didl import (
    parse_favorites,
    parse_queue,
    parse_track_metadata,
    radio_metadata,
    radio_uri,
)
from .errors import LocalAPIError, NetworkError, UnsupportedFeatureError
from .events import DEFAULT_SERVICES, EventService, SonosEvent
from .events.subscription import _EventSubscription
from .models import (
    Favorite,
    PlaybackState,
    PlayMode,
    PositionInfo,
    RepeatMode,
    SpeakerInfo,
    Track,
    TransportInfo,
)
from .parsing import _local_name
from .playback import _play_mode, _repeat_from_play_mode
from .protocol import _ControlNamespace, _duck_options, _UPnPService
from .soap import soap_call

DEFAULT_TIMEOUT_SECONDS = 15.0

# Playlists and albums hold tracks; a player only accepts them through its queue.
_CONTAINER_URI_PREFIXES = (
    "x-rincon-cpcontainer:",
    "x-rincon-playlist:",
    "file:///jffs/settings/savedqueues.rsq#",
)


class SpeakerClient:
    def __init__(
        self,
        ip: str,
        *,
        port: int = 1400,
        uid: str = "",
        room_name: str = "",
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx2.AsyncClient | None = None,
        resolve_transport: Callable[[], Awaitable[SpeakerClient]] | None = None,
        on_group_change: Callable[[], None] | None = None,
    ) -> None:
        """Control the player at ``ip``.

        ``resolve_transport`` returns the client of the current group coordinator,
        which receives transport, queue and group-volume commands. Without it the
        player addresses itself. ``on_group_change`` runs whenever that coordinator
        may have changed.
        """
        self._ip = ip
        self._port = port
        self._uid = uid
        self._room_name = room_name
        self._timeout_seconds = timeout_seconds
        self._resolve_transport = resolve_transport
        self._on_group_change = on_group_change
        self._close_lock = asyncio.Lock()
        self._closed = False
        self._owns_client = http_client is None
        self._http = (
            httpx2.AsyncClient(timeout=timeout_seconds)
            if http_client is None
            else http_client
        )
        self._websocket = AudioClipWebSocket(ip, timeout_seconds=timeout_seconds)
        self._clips = _AudioClipPlayer(
            ip,
            websocket=self._websocket,
            resolve_player_id=self._get_or_fetch_player_id,
        )
        self._event_subscriptions: set[_EventSubscription] = set()

    async def __aenter__(self) -> Self:
        self._ensure_open()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.close()

    @classmethod
    def from_speaker(
        cls,
        speaker: SpeakerInfo,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        http_client: httpx2.AsyncClient | None = None,
        resolve_transport: Callable[[], Awaitable[SpeakerClient]] | None = None,
        on_group_change: Callable[[], None] | None = None,
    ) -> Self:
        return cls(
            speaker.ip,
            port=speaker.port,
            uid=speaker.uid,
            room_name=speaker.room_name,
            timeout_seconds=timeout_seconds,
            http_client=http_client,
            resolve_transport=resolve_transport,
            on_group_change=on_group_change,
        )

    @property
    def base_url(self) -> str:
        return f"http://{self._ip}:{self._port}"

    @property
    def ip(self) -> str:
        return self._ip

    @property
    def port(self) -> int:
        return self._port

    @property
    def uid(self) -> str:
        return self._uid

    @property
    def room_name(self) -> str:
        """Room name as of the last discovery, or empty without one.

        ``get_room_name()`` asks the player instead.
        """
        return self._room_name

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def close(self) -> None:
        async with self._close_lock:
            if self._closed:
                return
            self._closed = True
            async with AsyncExitStack() as cleanup:
                if self._owns_client:
                    cleanup.push_async_callback(self._http.aclose)
                cleanup.push_async_callback(self._websocket.close)
                cleanup.push_async_callback(self._clips.close)
                for subscription in self._event_subscriptions:
                    cleanup.push_async_callback(subscription.close)
                self._event_subscriptions.clear()

    async def play_audio_clip(
        self,
        stream_url: str | None = None,
        *,
        options: AudioClipOptions,
        http_authorization: str | None = None,
    ) -> AudioClip:
        return await self._clips.play(
            stream_url, options=options, http_authorization=http_authorization
        )

    async def play_audio_clip_data(
        self,
        audio: bytes,
        *,
        options: AudioClipOptions,
        content_type: ClipContentType = ClipContentType.WAV,
        local_host: str | None = None,
    ) -> HostedAudioClip:
        return await self._clips.play_data(
            audio, options=options, content_type=content_type, local_host=local_host
        )

    async def cancel_audio_clip(self, clip_id: str) -> None:
        await self._clips.cancel(clip_id)

    async def stream_audio_clip(
        self,
        *,
        options: AudioClipOptions,
        content_type: ClipContentType = ClipContentType.WAV,
        prebuffer_bytes: int = 0,
        local_host: str | None = None,
    ) -> AudioClipStream:
        return await self._clips.stream(
            options=options,
            content_type=content_type,
            prebuffer_bytes=prebuffer_bytes,
            local_host=local_host,
        )

    async def prepare_audio(self) -> None:
        await self._clips.prepare()

    async def play_pcm(
        self,
        chunks: AsyncIterable[bytes],
        *,
        options: AudioClipOptions,
        sample_rate: int,
        channels: int = 1,
        sample_width: int = 2,
        prebuffer_seconds: float = 0.0,
        timeout_seconds: float | None = 60.0,
        local_host: str | None = None,
    ) -> AudioClip:
        return await self._clips.play_pcm(
            chunks,
            options=options,
            sample_rate=sample_rate,
            channels=channels,
            sample_width=sample_width,
            prebuffer_seconds=prebuffer_seconds,
            timeout_seconds=timeout_seconds,
            local_host=local_host,
        )

    async def play(self) -> None:
        await self._av_transport("Play", Speed="1")

    async def pause(self) -> None:
        await self._av_transport("Pause")

    async def stop(self) -> None:
        await self._av_transport("Stop")

    async def next(self) -> None:
        await self._av_transport("Next")

    async def previous(self) -> None:
        await self._av_transport("Previous")

    async def seek_queue(self, position: int) -> None:
        await self._av_transport("Seek", Unit="TRACK_NR", Target=str(position))

    async def seek(self, position: str) -> None:
        """Seek to an ``H:MM:SS`` position within the current track."""
        await self._av_transport("Seek", Unit="REL_TIME", Target=position)

    async def get_play_mode(self) -> PlayMode:
        result = await self._av_transport("GetTransportSettings")
        mode = result.get("PlayMode", PlayMode.NORMAL)
        try:
            return PlayMode(mode)
        except ValueError as exc:
            raise LocalAPIError(f"player reported unknown play mode {mode!r}") from exc

    async def set_play_mode(self, mode: PlayMode | str) -> None:
        mode = PlayMode(mode.upper())
        await self._av_transport("SetPlayMode", NewPlayMode=mode.value)

    async def set_shuffle(self, enabled: bool) -> PlayMode:
        current = await self.get_play_mode()
        repeat = _repeat_from_play_mode(current)
        mode = _play_mode(enabled, repeat)
        await self.set_play_mode(mode)
        return mode

    async def set_repeat(self, repeat: RepeatMode | str) -> PlayMode:
        repeat = RepeatMode(repeat)
        current = await self.get_play_mode()
        mode = _play_mode(current.startswith("SHUFFLE"), repeat)
        await self.set_play_mode(mode)
        return mode

    async def get_crossfade(self) -> bool:
        result = await self._av_transport("GetCrossfadeMode")
        return result.get("CrossfadeMode") == "1"

    async def set_crossfade(self, enabled: bool) -> None:
        await self._av_transport(
            "SetCrossfadeMode", CrossfadeMode="1" if enabled else "0"
        )

    async def configure_sleep_timer(self, duration: str | None) -> None:
        await self._av_transport(
            "ConfigureSleepTimer", NewSleepTimerDuration=duration or ""
        )

    async def play_uri(self, uri: str, *, title: str = "", radio: bool = False) -> None:
        if radio:
            uri = radio_uri(uri)
        metadata = radio_metadata(title or uri, uri) if radio else ""
        await self._av_transport(
            "SetAVTransportURI", CurrentURI=uri, CurrentURIMetaData=metadata
        )
        await self.play()

    async def open(
        self,
        value: str | Favorite,
        *,
        title: str = "",
        radio: bool = False,
        next_: bool = False,
    ) -> int | None:
        if next_:
            if isinstance(value, Favorite):
                _require_playable(value)
                return await self.enqueue_uri(
                    value.uri, metadata=value.metadata, next_=True
                )
            uri = radio_uri(value) if radio else value
            metadata = radio_metadata(title or uri, uri) if radio else ""
            return await self.enqueue_uri(uri, metadata=metadata, next_=True)
        if isinstance(value, Favorite):
            await self.open_favorite(value)
            return None
        await self.play_uri(value, title=title, radio=radio)
        return None

    async def enqueue_uri(
        self,
        uri: str,
        *,
        metadata: str = "",
        next_: bool = False,
        play: bool = False,
    ) -> int | None:
        result = await self._av_transport(
            "AddURIToQueue",
            EnqueuedURI=uri,
            EnqueuedURIMetaData=metadata,
            DesiredFirstTrackNumberEnqueued="0",
            EnqueueAsNext="1" if next_ else "0",
        )
        value = result.get("FirstTrackNumberEnqueued")
        position = int(value) if value and value.isdigit() else None
        if play and position is not None:
            transport = await self._transport_client()
            player_id = await transport._get_or_fetch_player_id()
            await self._av_transport(
                "SetAVTransportURI",
                CurrentURI=f"x-rincon-queue:{player_id}#0",
                CurrentURIMetaData="",
            )
            await self.seek_queue(position)
            await self.play()
        return position

    async def line_in(self, source: SpeakerInfo | str | None = None) -> None:
        source_uid = self._source_uid(source)
        await self.play_uri(f"x-rincon-stream:{source_uid}")

    async def tv(self) -> None:
        if not self._uid:
            raise ValueError(
                "tv playback requires a SpeakerClient created from a "
                "discovered SpeakerInfo with uid"
            )
        await self.play_uri(f"x-sonos-htastream:{self._uid}:spdif")

    async def get_volume(self) -> int:
        result = await self._rendering("GetVolume", Channel="Master")
        return int(result.get("CurrentVolume", "0"))

    async def set_volume(self, volume: int) -> None:
        volume = max(0, min(100, volume))
        await self._rendering("SetVolume", Channel="Master", DesiredVolume=str(volume))

    async def adjust_volume(self, delta: int) -> int:
        result = await self._rendering(
            "SetRelativeVolume",
            Channel="Master",
            Adjustment=str(max(-100, min(100, delta))),
        )
        return int(result["NewVolume"])

    async def get_group_volume(self) -> int:
        result = await self._group_rendering("GetGroupVolume")
        return int(result.get("CurrentVolume", "0"))

    async def set_group_volume(self, volume: int) -> None:
        volume = max(0, min(100, volume))
        await self._group_rendering("SetGroupVolume", DesiredVolume=str(volume))

    async def adjust_group_volume(self, delta: int) -> int:
        # The player scales its rooms by the proportions of the last snapshot, which
        # are outdated once a single room changed its volume.
        await self._group_rendering("SnapshotGroupVolume")
        result = await self._group_rendering(
            "SetRelativeGroupVolume", Adjustment=str(max(-100, min(100, delta)))
        )
        return int(result["NewVolume"])

    async def get_mute(self) -> bool:
        result = await self._rendering("GetMute", Channel="Master")
        return result.get("CurrentMute") == "1"

    async def set_mute(self, muted: bool) -> None:
        await self._rendering(
            "SetMute", Channel="Master", DesiredMute="1" if muted else "0"
        )

    async def toggle_mute(self) -> bool:
        muted = not await self.get_mute()
        await self.set_mute(muted)
        return muted

    async def duck(self, duration_millis: int | None = None) -> None:
        await self._player_volume("duck", _duck_options(duration_millis))

    async def unduck(self) -> None:
        await self._player_volume("unduck", {})

    async def get_transport_info(self) -> TransportInfo:
        result = await self._av_transport("GetTransportInfo")
        return TransportInfo.model_validate(result)

    async def get_position_info(self) -> PositionInfo:
        result = await self._av_transport("GetPositionInfo")
        return PositionInfo.model_validate(result)

    async def now_playing(self) -> PlaybackState:
        requests = (
            asyncio.create_task(self.get_transport_info()),
            asyncio.create_task(self.get_position_info()),
        )
        try:
            transport, position = await asyncio.gather(*requests)
        except BaseException:
            for request in requests:
                request.cancel()
            await asyncio.gather(*requests, return_exceptions=True)
            raise
        track = parse_track_metadata(
            position.track_metadata,
            uri=position.track_uri,
            duration=position.track_duration,
            position=position.track,
        )
        return PlaybackState(
            state=transport.state,
            track=track,
            relative_time=position.relative_time,
            absolute_time=position.absolute_time,
            track_duration=position.track_duration,
        )

    async def queue(self, *, start: int = 0, count: int = 100) -> list[Track]:
        result = await self._content_directory(
            "Browse",
            ObjectID="Q:0",
            BrowseFlag="BrowseDirectChildren",
            Filter="*",
            StartingIndex=str(start),
            RequestedCount=str(count),
            SortCriteria="",
        )
        return parse_queue(result.get("Result", ""), first_position=start + 1)

    async def clear_queue(self) -> None:
        await self._av_transport("RemoveAllTracksFromQueue")

    async def remove_queue_item(self, position: int) -> None:
        await self._av_transport("RemoveTrackFromQueue", ObjectID=f"Q:0/{position}")

    async def favorites(self) -> list[Favorite]:
        result = await self._content_directory(
            "Browse",
            ObjectID="FV:2",
            BrowseFlag="BrowseDirectChildren",
            Filter="*",
            StartingIndex="0",
            RequestedCount="1000",
            SortCriteria="",
        )
        return parse_favorites(result.get("Result", ""))

    async def open_favorite(self, favorite: Favorite) -> None:
        """Play a favorite now.

        Playlists and albums are appended to the queue and played from there.
        Favorites that are mere shortcuts into a music service have no audio of their
        own and raise ``UnsupportedFeatureError``.
        """
        _require_playable(favorite)
        if favorite.uri.startswith(_CONTAINER_URI_PREFIXES):
            await self.enqueue_uri(favorite.uri, metadata=favorite.metadata, play=True)
            return
        await self._av_transport(
            "SetAVTransportURI",
            CurrentURI=favorite.uri,
            CurrentURIMetaData=favorite.metadata,
        )
        await self.play()

    async def join(self, coordinator: SpeakerInfo | str) -> None:
        coordinator_uid = self._source_uid(coordinator)
        await self._regroup(
            "SetAVTransportURI",
            CurrentURI=f"x-rincon:{coordinator_uid}",
            CurrentURIMetaData="",
        )

    async def unjoin(self) -> None:
        await self._regroup("BecomeCoordinatorOfStandaloneGroup")

    async def watch(
        self,
        *,
        services: Sequence[str | EventService] = DEFAULT_SERVICES,
        callback_host: str | None = None,
        callback_port: int = 0,
    ) -> AsyncGenerator[SonosEvent]:
        self._ensure_open()
        subscription = _EventSubscription(
            self._ip,
            port=self._port,
            services=services,
            callback_host=callback_host,
            callback_port=callback_port,
            request_timeout_seconds=self._timeout_seconds,
            locate_coordinator=(
                None if self._resolve_transport is None else self._locate_coordinator
            ),
        )
        self._event_subscriptions.add(subscription)
        try:
            await subscription.start()
            async for event in subscription:
                yield event
        finally:
            await subscription.close()
            self._event_subscriptions.discard(subscription)

    async def get_zone_group_state(self) -> str:
        result = await self._soap(_UPnPService.ZONE_GROUP_TOPOLOGY, "GetZoneGroupState")
        return result.get("ZoneGroupState", "")

    async def get_room_name(self) -> str:
        result = await self._soap(_UPnPService.DEVICE_PROPERTIES, "GetZoneAttributes")
        return result.get("CurrentZoneName", "")

    async def _get_or_fetch_player_id(self) -> str:
        self._ensure_open()
        if self._uid:
            return self._uid
        try:
            response = await self._http.get(
                f"{self.base_url}/xml/device_description.xml"
            )
            response.raise_for_status()
        except httpx2.HTTPError as exc:
            raise NetworkError(
                f"cannot read Sonos device identity from {self._ip}: {exc}"
            ) from exc
        try:
            root = ElementTree.fromstring(response.content)
        except ElementTree.ParseError as exc:
            raise LocalAPIError("player returned invalid device metadata") from exc
        for element in root.iter():
            if _local_name(element.tag) == "UDN" and element.text:
                self._uid = element.text.strip().removeprefix("uuid:")
                if self._uid:
                    return self._uid
        raise LocalAPIError("player device metadata contains no UDN")

    async def _transport_client(self) -> SpeakerClient:
        self._ensure_open()
        if self._resolve_transport is None:
            return self
        return await self._resolve_transport()

    async def _locate_coordinator(self) -> tuple[str, int]:
        self._group_changed()
        transport = await self._transport_client()
        return transport.ip, transport.port

    def _group_changed(self) -> None:
        if self._on_group_change is not None:
            self._on_group_change()

    async def _regroup(self, action: str, **args: object) -> None:
        try:
            await self._soap(_UPnPService.AV_TRANSPORT, action, InstanceID="0", **args)
        finally:
            # A failed or cancelled request may still have reached the player.
            self._group_changed()

    async def _av_transport(self, action: str, **args: object) -> dict[str, str]:
        transport = await self._transport_client()
        return await transport._soap(
            _UPnPService.AV_TRANSPORT, action, InstanceID="0", **args
        )

    async def _player_volume(self, command: str, options: dict[str, object]) -> None:
        player_id = await self._get_or_fetch_player_id()
        await self._websocket.send_command(
            {
                "namespace": _ControlNamespace.PLAYER_VOLUME,
                "command": command,
                "playerId": player_id,
            },
            options,
        )

    async def _rendering(self, action: str, **args: object) -> dict[str, str]:
        return await self._soap(
            _UPnPService.RENDERING_CONTROL, action, InstanceID="0", **args
        )

    async def _group_rendering(self, action: str, **args: object) -> dict[str, str]:
        transport = await self._transport_client()
        return await transport._soap(
            _UPnPService.GROUP_RENDERING_CONTROL, action, InstanceID="0", **args
        )

    async def _content_directory(self, action: str, **args: object) -> dict[str, str]:
        transport = await self._transport_client()
        return await transport._soap(_UPnPService.CONTENT_DIRECTORY, action, **args)

    async def _soap(
        self, service: _UPnPService, action: str, **args: object
    ) -> dict[str, str]:
        self._ensure_open()
        return await soap_call(
            self._http,
            f"{self.base_url}{service.control_path}",
            service.urn,
            action,
            args,
        )

    def _source_uid(self, source: SpeakerInfo | str | None) -> str:
        if isinstance(source, SpeakerInfo):
            return source.uid
        if isinstance(source, str):
            return source.removeprefix("uuid:")
        if self._uid:
            return self._uid
        raise ValueError("line-in playback requires a source SpeakerInfo or RINCON uid")

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("speaker client is closed")


SonosClient = SpeakerClient


def _require_playable(favorite: Favorite) -> None:
    if not favorite.uri:
        raise UnsupportedFeatureError(
            f"favorite {favorite.title!r} is a shortcut without playable audio"
        )
