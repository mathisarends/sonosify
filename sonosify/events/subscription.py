import asyncio
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import NamedTuple, Self
from xml.etree import ElementTree

import httpx2

from sonosify.errors import SonosifyError, SubscriptionError
from sonosify.network import local_ip_for
from sonosify.parsing import int_or_none, parse_headers

from .models import SonosEvent, SubscriptionLost, SubscriptionRestored
from .parsing import parse_notify_event
from .registry import event_path
from .services import DEFAULT_SERVICES, EventService, require_service

logger = logging.getLogger("sonosify.events")

_SUBSCRIPTION_TIMEOUT_SECONDS = 300
_RENEW_INTERVAL_SECONDS = _SUBSCRIPTION_TIMEOUT_SECONDS / 2
_RETRY_INTERVAL_SECONDS = 5.0
_MAX_RETRY_INTERVAL_SECONDS = 60.0
_UNSUBSCRIBE_TIMEOUT_SECONDS = 2.0
_CALLBACK_TIMEOUT_SECONDS = 10.0
_MAX_NOTIFY_BYTES = 4 * 1024 * 1024

_COORDINATOR_SERVICES = frozenset(
    {
        EventService.AV_TRANSPORT,
        EventService.GROUP_RENDERING_CONTROL,
        EventService.QUEUE,
    }
)


class _PlayerAddress(NamedTuple):
    ip: str
    port: int


class _Lease(NamedTuple):
    service: EventService
    address: _PlayerAddress
    path: str
    sid: str


class EventSubscription:
    def __init__(
        self,
        ip: str,
        *,
        port: int = 1400,
        services: Sequence[str | EventService] = DEFAULT_SERVICES,
        callback_host: str | None = None,
        callback_port: int = 0,
        request_timeout_seconds: float = 15.0,
        locate_coordinator: Callable[[], Awaitable[tuple[str, int]]] | None = None,
    ) -> None:
        self._room = _PlayerAddress(ip, port)
        self._locate_coordinator = locate_coordinator
        self._services = tuple(require_service(service) for service in services)
        self._callback_host = callback_host
        self._callback_port = callback_port
        self._http = httpx2.AsyncClient(timeout=request_timeout_seconds)
        self._events: asyncio.Queue[SonosEvent] = asyncio.Queue()
        self._server: asyncio.AbstractServer | None = None
        self._startup: asyncio.Task[None] | None = None
        self._renewals: asyncio.Task[None] | None = None
        self._cleanup: asyncio.Task[None] | None = None
        self._follower: asyncio.Task[None] | None = None
        self._callback_base = ""
        self._callback_paths: dict[str, EventService] = {}
        self._leases: dict[EventService, _Lease] = {}
        self._pending_services: set[EventService] = set()
        self._lease_lock = asyncio.Lock()
        self._topology_changed = asyncio.Event()
        self._failures: dict[EventService, Exception] = {}

    async def __aenter__(self) -> Self:
        await self.start()
        return self

    async def __aexit__(self, exc_type: object, exc: object, traceback: object) -> None:
        await self.close()

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> SonosEvent:
        try:
            return await self._events.get()
        except asyncio.QueueShutDown:
            raise StopAsyncIteration from None

    async def start(self) -> None:
        if self._startup is None:
            self._startup = asyncio.create_task(self._start())
        try:
            await asyncio.shield(self._startup)
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        if self._cleanup is None:
            self._cleanup = asyncio.create_task(self._close())
        await asyncio.shield(self._cleanup)

    @property
    def _follows_coordinator(self) -> bool:
        return (
            self._locate_coordinator is not None
            and not _COORDINATOR_SERVICES.isdisjoint(self._services)
        )

    async def _start(self) -> None:
        callback_host = self._callback_host or await asyncio.to_thread(
            local_ip_for, self._room.ip
        )
        self._server = await asyncio.start_server(
            self._handle_connection, callback_host, self._callback_port
        )
        host, port, *_ = self._server.sockets[0].getsockname()
        self._callback_base = f"http://{host}:{port}"

        services = dict.fromkeys(self._services)
        coordinator = self._room
        if self._follows_coordinator:
            coordinator = await self._coordinator()
            services[EventService.ZONE_GROUP_TOPOLOGY] = None

        failures: dict[EventService, Exception] = {}
        rejected: httpx2.HTTPError | None = None
        for service in services:
            address = coordinator if service in _COORDINATOR_SERVICES else self._room
            try:
                self._leases[service] = await self._subscribe(service, address)
            except httpx2.HTTPError as exc:
                rejected = exc
                if _retryable_subscription_error(service, exc):
                    self._pending_services.add(service)
                    if service in self._services:
                        failures[service] = exc

        if self._leases.keys().isdisjoint(self._services):
            raise SubscriptionError(
                f"{self._room.ip} accepted no event subscription",
                services=self._services,
            ) from rejected

        self._report_health(failures)
        self._renewals = asyncio.create_task(self._renew_forever())
        if self._follows_coordinator:
            self._follower = asyncio.create_task(self._follow_coordinator())

    async def _close(self) -> None:
        tasks = [
            task
            for task in (self._startup, self._renewals, self._follower)
            if task is not None
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        self._events.shutdown(immediate=True)
        farewells = [self._unsubscribe(lease) for lease in self._leases.values()]
        await asyncio.gather(*farewells)
        self._leases.clear()
        self._callback_paths.clear()
        self._failures.clear()

        if self._server is not None:
            self._server.close()
            self._server.abort_clients()
            await self._server.wait_closed()
            self._server = None
        await self._http.aclose()

    async def _handle_connection(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            async with asyncio.timeout(_CALLBACK_TIMEOUT_SECONDS):
                await self._serve_notify(reader, writer)
        except (OSError, EOFError, asyncio.IncompleteReadError) as error:
            logger.debug("callback connection failed: %r", error)
        except asyncio.LimitOverrunError as error:
            logger.warning("oversized callback request headers: %r", error)
        finally:
            writer.close()
            with contextlib.suppress(OSError, asyncio.IncompleteReadError):
                await writer.wait_closed()

    async def _serve_notify(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        raw_headers = await reader.readuntil(b"\r\n\r\n")
        request_line, headers = parse_headers(raw_headers.decode(errors="ignore"))
        method, path, *_ = (*request_line.split(), "", "")
        length = int_or_none(headers.get("content-length")) or 0
        if length > _MAX_NOTIFY_BYTES:
            status = "413 Content Too Large"
        elif method.upper() != "NOTIFY":
            status = "405 Method Not Allowed"
        elif (service := self._callback_paths.get(path)) is None:
            status = "404 Not Found"
        else:
            status = "200 OK"
            body = await reader.readexactly(length)
            try:
                self._publish(service, body, headers)
            except asyncio.QueueShutDown:
                pass
            except (ElementTree.ParseError, ValueError) as error:
                logger.warning("unusable NOTIFY on %s: %r", path, error)
        writer.write(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\n\r\n".encode())
        await writer.drain()

    def _publish(
        self, service: EventService, body: bytes, headers: dict[str, str]
    ) -> None:
        if service is EventService.ZONE_GROUP_TOPOLOGY:
            self._topology_changed.set()
            if service not in self._services:
                return
        event = parse_notify_event(
            body,
            service=service,
            sid=headers.get("sid", ""),
            sequence=int_or_none(headers.get("seq")),
        )
        self._events.put_nowait(event)

    async def _renew_forever(self) -> None:
        retry = _RETRY_INTERVAL_SECONDS
        delay = retry if self._pending_services else _RENEW_INTERVAL_SECONDS
        while True:
            await asyncio.sleep(delay)
            if await self._renew_all():
                delay = retry
                retry = min(retry * 2, _MAX_RETRY_INTERVAL_SECONDS)
            else:
                delay = _RENEW_INTERVAL_SECONDS
                retry = _RETRY_INTERVAL_SECONDS

    async def _renew_all(self) -> dict[EventService, Exception]:
        failures: dict[EventService, Exception] = {}
        async with self._lease_lock:
            requests = {
                service: self._renew(lease) for service, lease in self._leases.items()
            }
            requests.update(
                (service, self._subscribe_pending(service))
                for service in self._pending_services
            )
            results = await asyncio.gather(*requests.values(), return_exceptions=True)
            for service, result in zip(requests, results, strict=True):
                match result:
                    case _Lease():
                        self._leases[service] = result
                        self._pending_services.discard(service)
                    case Exception():
                        failures[service] = result
        requested = {
            service: error
            for service, error in failures.items()
            if service in self._services
        }
        self._report_health(requested)
        return failures

    def _report_health(self, failures: dict[EventService, Exception]) -> None:
        previous, self._failures = self._failures, failures
        if failures and set(failures) != set(previous):
            error = next(iter(failures.values()))
            logger.warning(
                "%s stopped renewing %s: %r",
                self._room.ip,
                ", ".join(failures),
                error,
            )
            self._events.put_nowait(
                SubscriptionLost(affected_services=tuple(failures), error=f"{error!r}")
            )
        elif previous and not failures:
            logger.info("%s renewed %s again", self._room.ip, ", ".join(previous))
            self._events.put_nowait(
                SubscriptionRestored(affected_services=tuple(previous))
            )

    async def _follow_coordinator(self) -> None:
        while True:
            await self._topology_changed.wait()
            self._topology_changed.clear()
            try:
                await self._move_to_coordinator()
            except (SonosifyError, httpx2.HTTPError) as error:
                logger.warning("%s lost its coordinator: %r", self._room.ip, error)
            except Exception:
                logger.exception("%s cannot follow its coordinator", self._room.ip)
            else:
                continue
            await asyncio.sleep(_RETRY_INTERVAL_SECONDS)
            self._topology_changed.set()

    async def _move_to_coordinator(self) -> None:
        coordinator = await self._coordinator()
        async with self._lease_lock:
            for previous in tuple(self._leases.values()):
                if (
                    previous.service not in _COORDINATOR_SERVICES
                    or previous.address == coordinator
                ):
                    continue
                self._leases[previous.service] = await self._subscribe(
                    previous.service, coordinator
                )
                self._callback_paths.pop(previous.path, None)
                await self._unsubscribe(previous)

    async def _subscribe_pending(self, service: EventService) -> _Lease:
        address = (
            await self._coordinator()
            if service in _COORDINATOR_SERVICES
            else self._room
        )
        return await self._subscribe(service, address)

    async def _coordinator(self) -> _PlayerAddress:
        if self._locate_coordinator is None:
            return self._room
        return _PlayerAddress(*await self._locate_coordinator())

    async def _subscribe(
        self, service: EventService, address: _PlayerAddress
    ) -> _Lease:
        path = f"/sonosify/{service}/{uuid.uuid4().hex}"
        self._callback_paths[path] = service
        try:
            sid = await self._request_subscription(service, address, path)
        except BaseException:
            del self._callback_paths[path]
            raise
        return _Lease(service, address, path, sid)

    async def _renew(self, lease: _Lease) -> _Lease:
        try:
            sid = await self._request(
                lease.service,
                lease.address,
                SID=lease.sid,
                TIMEOUT=f"Second-{_SUBSCRIPTION_TIMEOUT_SECONDS}",
            )
        except httpx2.HTTPStatusError:
            sid = await self._request_subscription(
                lease.service, lease.address, lease.path
            )
        return lease._replace(sid=sid)

    async def _request_subscription(
        self, service: EventService, address: _PlayerAddress, path: str
    ) -> str:
        return await self._request(
            service,
            address,
            CALLBACK=f"<{self._callback_base}{path}>",
            NT="upnp:event",
            TIMEOUT=f"Second-{_SUBSCRIPTION_TIMEOUT_SECONDS}",
        )

    async def _request(
        self, service: EventService, address: _PlayerAddress, **headers: str
    ) -> str:
        response = await self._http.request(
            "SUBSCRIBE", _event_url(service, address), headers=headers
        )
        response.raise_for_status()
        return response.headers.get("SID", "")

    async def _unsubscribe(self, lease: _Lease) -> None:
        with contextlib.suppress(httpx2.HTTPError, TimeoutError):
            async with asyncio.timeout(_UNSUBSCRIBE_TIMEOUT_SECONDS):
                await self._http.request(
                    "UNSUBSCRIBE",
                    _event_url(lease.service, lease.address),
                    headers={"SID": lease.sid},
                )


def _retryable_subscription_error(
    service: EventService, error: httpx2.HTTPError
) -> bool:
    if isinstance(error, httpx2.HTTPStatusError):
        status = error.response.status_code
        if status == 503 and service is EventService.HT_CONTROL:
            return False
        return status in {408, 429} or 500 <= status < 600
    return isinstance(error, httpx2.TransportError)


def _event_url(service: EventService, address: _PlayerAddress) -> str:
    return f"http://{address.ip}:{address.port}{event_path(service)}"
