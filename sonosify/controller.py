import asyncio
import functools
import logging
import time
from collections.abc import AsyncGenerator, Sequence
from contextlib import AsyncExitStack, aclosing
from typing import Self

import httpx2

from .client import DEFAULT_TIMEOUT_SECONDS, SpeakerClient
from .discovery import _DEFAULT_DISCOVERY_TIMEOUT_SECONDS, _regrouped, discover
from .errors import LocalAPIError, UPnPError
from .events import DEFAULT_SERVICES, EventService, SonosEvent
from .models import SpeakerInfo
from .topology import SonosSystem

logger = logging.getLogger(__name__)

# Groups also change from outside, such as in the Sonos app. This bounds how long a
# command can still go to the previous coordinator.
_TOPOLOGY_MAX_AGE_SECONDS = 5.0


class SonosController:
    def __init__(
        self,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        discovery_timeout_seconds: float = _DEFAULT_DISCOVERY_TIMEOUT_SECONDS,
        include_invisible: bool = False,
    ) -> None:
        self._timeout_seconds = timeout_seconds
        self._discovery_timeout_seconds = discovery_timeout_seconds
        self._include_invisible = include_invisible
        self._system: SonosSystem | None = None
        self._topology_expires_at = 0.0
        self._topology_generation = 0
        self._topology_lock = asyncio.Lock()
        self._lock = asyncio.Lock()
        self._lifecycle_lock = asyncio.Lock()
        self._discovery_task: asyncio.Task[SonosSystem] | None = None
        self._http: httpx2.AsyncClient | None = None
        self._clients: dict[tuple[str, int], SpeakerClient] = {}
        self._retired_clients: set[SpeakerClient] = set()

    async def __aenter__(self) -> Self:
        async with self._lifecycle_lock, self._lock:
            if self._http is not None:
                raise RuntimeError("controller context is already open")
            self._http = httpx2.AsyncClient(timeout=self._timeout_seconds)
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.close()

    async def close(self) -> None:
        async with self._lifecycle_lock:
            async with self._lock:
                http, self._http = self._http, None
                clients, self._clients = self._clients, {}
                retired, self._retired_clients = self._retired_clients, set()
                discovery, self._discovery_task = self._discovery_task, None
                self._system = None
            async with AsyncExitStack() as cleanup:
                if http is not None:
                    cleanup.push_async_callback(http.aclose)
                for client in (*clients.values(), *retired):
                    cleanup.push_async_callback(client.close)
                if discovery is not None:
                    cleanup.push_async_callback(_cancel_task, discovery)

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    @property
    def discovery_timeout_seconds(self) -> float:
        return self._discovery_timeout_seconds

    @property
    def include_invisible(self) -> bool:
        return self._include_invisible

    @property
    def system(self) -> SonosSystem | None:
        return self._system

    async def discover(self) -> SonosSystem:
        return await self._get_system(refresh=True)

    async def speakers(self) -> tuple[SpeakerClient, ...]:
        http = self._require_open()
        system = await self._get_system()
        clients = []
        for speaker in system.speakers:
            client = await self._client_for(speaker, http)
            clients.append(client)
        return tuple(clients)

    async def speaker(
        self, room: str | None = None, *, ip: str | None = None
    ) -> SpeakerClient:
        if room is not None and ip is not None:
            raise ValueError("pass either a room name or an IP address")
        http = self._require_open()
        if ip is not None:
            address = SpeakerInfo(ip=ip, room_name="")
            target = _member(self._system, address) or address
        else:
            system = await self._get_system()
            target = system.find(room, include_invisible=self._include_invisible)
        return await self._client_for(target, http)

    async def _client_for(
        self, target: SpeakerInfo, http: httpx2.AsyncClient
    ) -> SpeakerClient:
        previous = None
        async with self._lock:
            self._require_session(http)
            key = (target.ip, target.port)
            client = self._clients.get(key)
            if (
                client is not None
                and target.uid
                and client.uid
                and target.uid != client.uid
            ):
                previous, client = client, None
                self._retired_clients.add(previous)
            if client is None or client.is_closed:
                client = SpeakerClient.from_speaker(
                    target,
                    timeout_seconds=self._timeout_seconds,
                    http_client=http,
                    resolve_transport=functools.partial(
                        self._transport_for, target, http
                    ),
                    on_group_change=self._expire_topology,
                )
                self._clients[key] = client
        if previous is not None:
            await previous.close()
            self._retired_clients.discard(previous)
        return client

    async def _transport_for(
        self, target: SpeakerInfo, http: httpx2.AsyncClient
    ) -> SpeakerClient:
        self._require_session(http)
        async with self._topology_lock:
            system = self._system
            if _member(system, target) is None:
                # A direct IP can belong to a different household. Its topology
                # is only used to route this command.
                seed = SonosSystem((target,), (), self._timeout_seconds)
                system = await self._read_topology(target, http, seed)
                if _member(self._system, target) is not None:
                    system = self._system
            elif time.monotonic() >= self._topology_expires_at:
                await self._refresh_topology(target, http)
                system = self._system
        self._require_session(http)
        member = _member(system, target)
        if system is not None and member is not None:
            target = system.coordinator_for(member)
        return await self._client_for(target, http)

    async def _refresh_topology(
        self, target: SpeakerInfo, http: httpx2.AsyncClient
    ) -> None:
        self._require_session(http)
        system = self._system
        if system is None:
            return
        generation = self._topology_generation
        refreshed = await self._read_topology(target, http, system)
        self._require_session(http)
        if self._system is not system:
            # Discovery installed a newer snapshot while the player was responding.
            return
        if refreshed is not None:
            self._system = refreshed
        self._topology_read(generation)

    async def _read_topology(
        self, target: SpeakerInfo, http: httpx2.AsyncClient, system: SonosSystem
    ) -> SonosSystem | None:
        client = await self._client_for(target, http)
        try:
            return await _regrouped(
                system, client, include_invisible=self._include_invisible
            )
        except (LocalAPIError, UPnPError) as error:
            # Large households on old firmware cannot report their topology. An
            # unreachable player fails the command instead of risking a wrong room.
            logger.debug("%s cannot report its group: %r", target.ip, error)
            return None

    def _expire_topology(self) -> None:
        self._topology_generation += 1
        self._topology_expires_at = 0.0

    def _topology_read(self, generation: int) -> None:
        # A group change while the topology was read may be missing from it.
        if generation == self._topology_generation:
            self._topology_expires_at = time.monotonic() + _TOPOLOGY_MAX_AGE_SECONDS
        for speaker in () if self._system is None else self._system.speakers:
            client = self._clients.get((speaker.ip, speaker.port))
            if client is not None and client.uid in {"", speaker.uid}:
                client._uid = speaker.uid
                client._room_name = speaker.room_name

    async def watch(
        self,
        room: str | None = None,
        *,
        ip: str | None = None,
        services: Sequence[str | EventService] = DEFAULT_SERVICES,
        callback_host: str | None = None,
        callback_port: int = 0,
    ) -> AsyncGenerator[SonosEvent]:
        http = self._require_open()
        client = await self.speaker(room, ip=ip)
        self._require_session(http)
        events = client.watch(
            services=services,
            callback_host=callback_host,
            callback_port=callback_port,
        )
        async with aclosing(events):
            async for event in events:
                yield event

    async def play(self, room: str | None = None, *, ip: str | None = None) -> None:
        client = await self.speaker(room, ip=ip)
        await client.play()

    async def pause(self, room: str | None = None, *, ip: str | None = None) -> None:
        client = await self.speaker(room, ip=ip)
        await client.pause()

    async def stop(self, room: str | None = None, *, ip: str | None = None) -> None:
        client = await self.speaker(room, ip=ip)
        await client.stop()

    async def set_volume(
        self, volume: int, room: str | None = None, *, ip: str | None = None
    ) -> None:
        client = await self.speaker(room, ip=ip)
        await client.set_volume(volume)

    def _require_open(self) -> httpx2.AsyncClient:
        if self._http is None:
            raise RuntimeError(
                "open the controller with 'async with SonosController() as sonos'"
            )
        return self._http

    def _require_session(self, http: httpx2.AsyncClient) -> None:
        if self._require_open() is not http:
            raise RuntimeError("controller context changed during operation")

    async def _get_system(self, *, refresh: bool = False) -> SonosSystem:
        async with self._lock:
            http = self._require_open()
            if self._system is not None and not refresh:
                return self._system
            task = self._discovery_task
            if task is None or task.done():
                task = asyncio.create_task(self._discover(http))
                task.add_done_callback(self._discovery_finished)
                self._discovery_task = task
        # Cancelling one lookup must not cancel discovery for other callers.
        return await asyncio.shield(task)

    async def _discover(self, http: httpx2.AsyncClient) -> SonosSystem:
        generation = self._topology_generation
        system = await discover(
            timeout_seconds=self._timeout_seconds,
            discovery_timeout_seconds=self._discovery_timeout_seconds,
            include_invisible=self._include_invisible,
        )
        async with self._lock:
            self._require_session(http)
            self._system = system
            self._topology_read(generation)
        return system

    def _discovery_finished(self, task: asyncio.Task[SonosSystem]) -> None:
        if self._discovery_task is task:
            self._discovery_task = None
        if not task.cancelled():
            task.exception()


def _member(system: SonosSystem | None, target: SpeakerInfo) -> SpeakerInfo | None:
    if system is None:
        return None
    address = (target.ip, target.port)
    return next((s for s in system.speakers if (s.ip, s.port) == address), None)


async def _cancel_task(task: asyncio.Task[object]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
