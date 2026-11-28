from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable

import httpx2
import pytest

import sonosify.events.subscription as subscription_module
from sonosify import (
    AVTransportEvent,
    EventService,
    EventSubscription,
    SonosEvent,
    SubscriptionError,
    SubscriptionLost,
    SubscriptionRestored,
)


class _FakeHttpClient:
    """Stands in for the httpx2.AsyncClient used for SUBSCRIBE/UNSUBSCRIBE."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.renew_status = 200
        self.unimplemented: set[str] = set()
        self.failure: Exception | None = None
        self.before_subscribe: Callable[[str], Awaitable[None]] | None = None
        self._sid_counter = 0
        self.closed = False

    @property
    def renewals(self) -> list[tuple[str, str, dict[str, str]]]:
        return [request for request in self.requests if "SID" in request[2]]

    @property
    def callback(self) -> httpx2.URL:
        _, _, headers = self.requests[0]
        return httpx2.URL(headers["CALLBACK"].strip("<>"))

    async def notify(self, body: bytes) -> bytes:
        reader, writer = await asyncio.open_connection(
            self.callback.host, self.callback.port
        )
        head = (
            f"NOTIFY {self.callback.path} HTTP/1.1\r\n"
            f"SID: uuid:sub-1\r\nContent-Length: {len(body)}\r\n\r\n"
        )
        writer.write(head.encode() + body)
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        return response

    async def request(
        self, method: str, url: str, *, headers: dict[str, str]
    ) -> httpx2.Response:
        self.requests.append((method, url, headers))
        request = httpx2.Request(method, url)
        if method != "SUBSCRIBE":
            return httpx2.Response(200, request=request)
        if self.before_subscribe is not None:
            await self.before_subscribe(url)
        if self.failure is not None:
            raise self.failure
        if any(path in url for path in self.unimplemented):
            raise httpx2.HTTPStatusError(
                "service unavailable",
                request=request,
                response=httpx2.Response(503, request=request),
            )
        if "SID" in headers and self.renew_status != 200:
            raise httpx2.HTTPStatusError(
                "renewal rejected",
                request=request,
                response=httpx2.Response(self.renew_status, request=request),
            )
        self._sid_counter += 1
        return httpx2.Response(
            200, headers={"SID": f"uuid:sub-{self._sid_counter}"}, request=request
        )

    async def aclose(self) -> None:
        self.closed = True


@pytest.fixture
def fake_http(monkeypatch: pytest.MonkeyPatch) -> _FakeHttpClient:
    fake = _FakeHttpClient()
    monkeypatch.setattr(
        subscription_module.httpx2, "AsyncClient", lambda **kwargs: fake
    )
    monkeypatch.setattr(
        subscription_module, "_local_ip_for", lambda remote_ip: "127.0.0.1"
    )
    return fake


@pytest.fixture
def fast_renewals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subscription_module, "_MIN_RENEW_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(subscription_module, "_RETRY_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(subscription_module, "_MAX_RETRY_INTERVAL_SECONDS", 0.02)


async def test_start_subscribes_to_each_configured_service(
    fake_http: _FakeHttpClient,
) -> None:
    subscription = EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    )
    await subscription.start()
    try:
        assert len(fake_http.requests) == 1
        method, url, headers = fake_http.requests[0]
        assert method == "SUBSCRIBE"
        assert url == "http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"
        assert headers["NT"] == "upnp:event"
        assert "CALLBACK" in headers
    finally:
        await subscription.close()


async def test_start_is_idempotent(fake_http: _FakeHttpClient) -> None:
    subscription = EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    )
    await subscription.start()
    await subscription.start()
    await subscription.close()

    subscribe_calls = [r for r in fake_http.requests if r[0] == "SUBSCRIBE"]
    assert len(subscribe_calls) == 1


async def test_close_unsubscribes_all_services(fake_http: _FakeHttpClient) -> None:
    subscription = EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT, EventService.RENDERING_CONTROL),
    )
    await subscription.start()
    await subscription.close()

    methods = [request[0] for request in fake_http.requests]
    assert methods.count("SUBSCRIBE") == 2
    assert methods.count("UNSUBSCRIBE") == 2


async def test_callback_server_rejects_non_notify_methods(
    fake_http: _FakeHttpClient,
) -> None:
    async def send_get() -> bytes:
        reader, writer = await asyncio.open_connection(
            fake_http.callback.host, fake_http.callback.port
        )
        writer.write(b"GET /MediaRenderer/AVTransport/Event HTTP/1.1\r\n\r\n")
        await writer.drain()
        response = await reader.read()
        writer.close()
        await writer.wait_closed()
        return response

    subscription = EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT,),
        callback_host="127.0.0.1",
    )
    await subscription.start()
    assert subscription.callback_host == "127.0.0.1"
    try:
        response = await send_get()
    finally:
        await subscription.close()

    assert response.startswith(b"HTTP/1.1 405 Method Not Allowed")


def test_callback_port_exposes_the_requested_port() -> None:
    subscription = EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), callback_port=12345
    )

    assert subscription.callback_port == 12345


async def test_notify_request_is_parsed_and_queued(fake_http: _FakeHttpClient) -> None:
    body = (
        b'<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
        b"<e:property><LastChange>"
        b"&lt;Event xmlns=&quot;urn:schemas-upnp-org:metadata-1-0/AVT/&quot;&gt;"
        b"&lt;InstanceID val=&quot;0&quot;&gt;"
        b"&lt;TransportState val=&quot;PLAYING&quot;/&gt;"
        b"&lt;/InstanceID&gt;&lt;/Event&gt;"
        b"</LastChange></e:property>"
        b"</e:propertyset>"
    )

    subscription = EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    )
    await subscription.start()
    try:
        await fake_http.notify(body)
        event = await subscription.next_event(timeout_seconds=2)
    finally:
        await subscription.close()

    assert event.service == EventService.AV_TRANSPORT
    assert event.transport_state.value == "PLAYING"


async def test_events_iterator_yields_queued_events(fake_http: _FakeHttpClient) -> None:
    body = (
        b'<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
        b"<e:property><ZoneName>Kitchen</ZoneName></e:property>"
        b"</e:propertyset>"
    )

    async def run() -> object:
        subscription = EventSubscription(
            "192.168.1.10", services=(EventService.AV_TRANSPORT,)
        )
        await subscription.start()
        try:
            await fake_http.notify(body)
            async for event in subscription.events(timeout_seconds=2):
                return event
        finally:
            await subscription.close()
        raise AssertionError("no event received")

    event = await run()

    assert event.values == {"ZoneName": "Kitchen"}


async def test_async_context_manager_starts_and_closes(
    fake_http: _FakeHttpClient,
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        connected = subscription.connected

    assert connected
    assert not subscription.connected
    assert fake_http.closed


def test_unknown_service_is_rejected_before_any_request(
    fake_http: _FakeHttpClient,
) -> None:
    with pytest.raises(ValueError, match="unsupported event service"):
        EventSubscription("192.168.1.10", services=("nonexistent",))

    assert fake_http.requests == []


async def test_services_the_player_does_not_implement_are_skipped(
    fake_http: _FakeHttpClient,
) -> None:
    fake_http.unimplemented = {"/HTControl/Event"}

    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.HT_CONTROL, EventService.AV_TRANSPORT),
    ) as subscription:
        assert subscription.services == (
            EventService.HT_CONTROL,
            EventService.AV_TRANSPORT,
        )
        result = subscription.subscribed_services
    assert result == (EventService.AV_TRANSPORT,)


async def test_start_fails_when_no_service_accepts_the_subscription(
    fake_http: _FakeHttpClient,
) -> None:
    fake_http.unimplemented = {"/HTControl/Event"}

    async def run() -> None:
        async with EventSubscription(
            "192.168.1.10", services=(EventService.HT_CONTROL,)
        ):
            pass

    with pytest.raises(SubscriptionError) as error:
        await run()

    assert error.value.services == (EventService.HT_CONTROL,)
    assert isinstance(error.value.__cause__, httpx2.HTTPStatusError)


async def test_skipped_service_is_not_renewed(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_MIN_RENEW_INTERVAL_SECONDS", 0.01)
    fake_http.unimplemented = {"/HTControl/Event"}

    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.HT_CONTROL, EventService.AV_TRANSPORT),
        timeout_seconds=0,
    ):
        await _until(lambda: bool(fake_http.renewals))

    renewed = {url for _, url, _ in fake_http.renewals}
    assert renewed == {"http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"}


async def test_run_dispatches_events_to_registered_handlers(
    fake_http: _FakeHttpClient,
) -> None:
    body = (
        b'<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
        b"<e:property><LastChange>"
        b"&lt;Event xmlns=&quot;urn:schemas-upnp-org:metadata-1-0/AVT/&quot;&gt;"
        b"&lt;InstanceID val=&quot;0&quot;&gt;"
        b"&lt;TransportState val=&quot;PLAYING&quot;/&gt;"
        b"&lt;/InstanceID&gt;&lt;/Event&gt;"
        b"</LastChange></e:property>"
        b"</e:propertyset>"
    )

    seen: list[AVTransportEvent] = []
    received = asyncio.Event()
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:

        @subscription.on(AVTransportEvent)
        def collect(event: AVTransportEvent) -> None:
            seen.append(event)
            received.set()

        dispatcher = asyncio.create_task(subscription.run())
        await fake_http.notify(body)
        await asyncio.wait_for(received.wait(), timeout=2)
        dispatcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(dispatcher, timeout=2)

    assert [event.transport_state for event in seen] == ["PLAYING"]


async def test_subscriptions_are_renewed_before_they_lapse(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_MIN_RENEW_INTERVAL_SECONDS", 0.01)

    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), timeout_seconds=0
    ):
        await _until(lambda: bool(fake_http.renewals))

    _, url, headers = fake_http.renewals[0]
    assert url == "http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"
    assert headers["SID"] == "uuid:sub-1"
    assert "CALLBACK" not in headers


async def test_rejected_renewal_falls_back_to_a_fresh_subscription(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_MIN_RENEW_INTERVAL_SECONDS", 0.01)
    fake_http.renew_status = 412

    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), timeout_seconds=0
    ):
        await _until(lambda: bool(fake_http.renewals))
        await _until(lambda: fake_http.renewals[-1][2]["SID"] != "uuid:sub-1")
        _, _, headers = fake_http.renewals[-1]
        result = headers["SID"]
    assert result == "uuid:sub-2"


async def test_renewal_loop_survives_transport_errors_and_recovers(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    """A speaker that drops off the network must be picked up again."""

    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), timeout_seconds=0
    ) as subscription:
        await _until(lambda: bool(fake_http.renewals))
        fake_http.failure = httpx2.ConnectError("network is unreachable")
        await _until(lambda: not subscription.connected)
        lost = subscription.failing_services

        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts + 2)

        fake_http.failure = None
        await _until(lambda: subscription.connected)
        recovered = subscription.failing_services

    assert lost == (EventService.AV_TRANSPORT,)
    assert recovered == ()


async def test_renewal_loop_survives_unexpected_errors(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    """Anything but cancellation: a dead task means a silent process forever."""

    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), timeout_seconds=0
    ) as subscription:
        fake_http.failure = RuntimeError("something nobody expected")
        await _until(lambda: not subscription.connected)
        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts + 2)
        fake_http.failure = None
        await _until(lambda: subscription.connected)
        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts)
        connected = subscription.connected

    assert connected


async def test_connection_loss_and_recovery_are_delivered_as_events(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    seen: list[SonosEvent] = []
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), timeout_seconds=0
    ) as subscription:

        @subscription.on(SubscriptionLost, SubscriptionRestored)
        def collect(event: SonosEvent) -> None:
            seen.append(event)

        dispatcher = asyncio.create_task(subscription.run())
        fake_http.failure = httpx2.ConnectError("network is unreachable")
        await _until(lambda: bool(seen))
        fake_http.failure = None
        await _until(lambda: len(seen) > 1)
        dispatcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(dispatcher, timeout=2)
    lost, restored, *rest = seen

    assert isinstance(lost, SubscriptionLost)
    assert lost.affected_services == (EventService.AV_TRANSPORT,)
    assert "network is unreachable" in lost.error
    assert isinstance(restored, SubscriptionRestored)
    assert restored.affected_services == (EventService.AV_TRANSPORT,)
    assert rest == []


async def test_connection_loss_is_reported_once_per_outage(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,), timeout_seconds=0
    ) as subscription:
        fake_http.failure = httpx2.ConnectError("network is unreachable")
        await _until(lambda: not subscription.connected)
        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts + 3)
        first = await subscription.next_event(timeout_seconds=2)
        with pytest.raises(TimeoutError):
            await subscription.next_event(timeout_seconds=0.05)

    assert isinstance(first, SubscriptionLost)


async def test_failing_handler_does_not_end_the_dispatch_loop(
    fake_http: _FakeHttpClient,
) -> None:
    seen: list[str] = []
    received = asyncio.Event()
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:

        @subscription.on()
        def broken(event: SonosEvent) -> None:
            raise RuntimeError("boom")

        @subscription.on()
        def collect(event: SonosEvent) -> None:
            seen.append(event.values.get("ZoneName", ""))
            received.set()

        dispatcher = asyncio.create_task(subscription.run())
        for room in ("Kitchen", "Bedroom"):
            received.clear()
            await fake_http.notify(_zone_name_body(room))
            await asyncio.wait_for(received.wait(), timeout=2)
        assert not dispatcher.done()
        dispatcher.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(dispatcher, timeout=2)

    assert seen == ["Kitchen", "Bedroom"]


async def test_callback_server_survives_a_broken_request(
    fake_http: _FakeHttpClient,
) -> None:
    """A truncated or aborted NOTIFY must not take the callback server down."""

    async def send_broken() -> None:
        _, writer = await asyncio.open_connection(
            fake_http.callback.host, fake_http.callback.port
        )
        writer.write(b"NOTIFY /nope HTTP/1.1\r\nContent-Length: 400\r\n\r\nshort")
        await writer.drain()
        writer.close()
        with contextlib.suppress(OSError):
            await writer.wait_closed()

    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        await send_broken()
        await fake_http.notify(_zone_name_body("Kitchen"))
        event = await subscription.next_event(timeout_seconds=2)

    assert event.values == {"ZoneName": "Kitchen"}


async def test_unparsable_notify_is_acknowledged_and_skipped(
    fake_http: _FakeHttpClient,
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        response = await fake_http.notify(b"<not really xml")
        await fake_http.notify(_zone_name_body("Kitchen"))
        event = await subscription.next_event(timeout_seconds=2)

    assert response.startswith(b"HTTP/1.1 200 OK")
    assert event.values == {"ZoneName": "Kitchen"}


def _zone_name_body(room: str) -> bytes:
    return (
        b'<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
        b"<e:property><ZoneName>" + room.encode() + b"</ZoneName></e:property>"
        b"</e:propertyset>"
    )


async def _until(condition: Callable[[], bool], *, timeout: float = 2.0) -> None:
    async def wait() -> None:
        while not condition():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout=timeout)


@pytest.mark.parametrize("cancel_start", [False, True])
async def test_interrupted_start_cleans_up_partial_subscriptions(
    fake_http: _FakeHttpClient, cancel_start: bool
) -> None:
    blocked = asyncio.Event()
    startup_error = RuntimeError("startup failed")

    async def interrupt(url: str) -> None:
        if "RenderingControl" in url:
            blocked.set()
            if not cancel_start:
                raise startup_error
            await asyncio.Event().wait()

    fake_http.before_subscribe = interrupt
    subscription = EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT, EventService.RENDERING_CONTROL),
    )
    startup = asyncio.create_task(subscription.start())
    await asyncio.wait_for(blocked.wait(), timeout=1.0)
    if cancel_start:
        startup.cancel()
    with pytest.raises(
        asyncio.CancelledError if cancel_start else RuntimeError
    ) as error:
        await asyncio.wait_for(startup, timeout=1.0)

    assert cancel_start or error.value is startup_error
    assert not subscription.connected
    assert subscription.subscribed_services == ()
    assert fake_http.closed
    unsubscribed = [
        url for method, url, _ in fake_http.requests if method == "UNSUBSCRIBE"
    ]
    assert unsubscribed == ["http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"]
    with pytest.raises(OSError):
        await asyncio.wait_for(fake_http.notify(b""), timeout=5.0)


async def test_callback_server_start_failure_closes_http_client(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail_to_bind(*args: object, **kwargs: object) -> None:
        raise OSError("address already in use")

    monkeypatch.setattr(subscription_module.asyncio, "start_server", fail_to_bind)

    subscription = EventSubscription("192.168.1.10", callback_host="127.0.0.1")
    with pytest.raises(OSError, match="address already in use"):
        await subscription.start()
    assert fake_http.closed
    assert not subscription.connected
