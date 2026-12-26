from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from typing import NamedTuple

import httpx2
import pytest

import sonosify.client as client_module
import sonosify.events.subscription as subscription_module
from sonosify import (
    AVTransportEvent,
    EventService,
    InvalidArgumentError,
    NetworkError,
    SonosController,
    SonosEvent,
    SpeakerClient,
    SubscriptionError,
    SubscriptionLost,
    SubscriptionRestored,
)
from sonosify.events.subscription import (
    EventSubscription,
)


class _FakeHttpClient:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.renew_status = 200
        self.unimplemented: set[str] = set()
        self.failure: Exception | None = None
        self.unresponsive = False
        self.before_subscribe: Callable[[str], Awaitable[None]] | None = None
        self._sid_counter = 0
        self.closed = False

    @property
    def renewals(self) -> list[tuple[str, str, dict[str, str]]]:
        return [request for request in self.requests if "SID" in request[2]]

    @property
    def callback(self) -> httpx2.URL:
        return self.callback_for("")

    def callback_for(self, event_url: str) -> httpx2.URL:
        callbacks = [
            headers["CALLBACK"]
            for _, url, headers in self.requests
            if event_url in url and "CALLBACK" in headers
        ]
        return httpx2.URL(callbacks[0].strip("<>"))

    async def notify(self, body: bytes, callback: httpx2.URL | None = None) -> bytes:
        callback = callback or self.callback
        reader, writer = await asyncio.open_connection(callback.host, callback.port)
        head = (
            f"NOTIFY {callback.path} HTTP/1.1\r\n"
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
        if self.unresponsive:
            await asyncio.Event().wait()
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
        subscription_module, "local_ip_for", lambda remote_ip: "127.0.0.1"
    )
    return fake


@pytest.fixture
def fast_renewals(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subscription_module, "_RENEW_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(subscription_module, "_RETRY_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(subscription_module, "_MAX_RETRY_INTERVAL_SECONDS", 0.02)


async def test_start_subscribes_to_each_configured_service(
    fake_http: _FakeHttpClient,
) -> None:
    async with EventSubscription("192.168.1.10", services=(EventService.AV_TRANSPORT,)):
        assert len(fake_http.requests) == 1
        method, url, headers = fake_http.requests[0]
        assert method == "SUBSCRIBE"
        assert url == "http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"
        assert headers["NT"] == "upnp:event"
        assert "CALLBACK" in headers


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

    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT,),
        callback_host="127.0.0.1",
    ):
        response = await send_get()

    assert response.startswith(b"HTTP/1.1 405 Method Not Allowed")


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

    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        await fake_http.notify(body)
        event = await asyncio.wait_for(anext(subscription), timeout=2)

    assert event.service == EventService.AV_TRANSPORT
    assert event.transport_state.value == "PLAYING"


class _Watch(NamedTuple):
    owner: SpeakerClient | SonosController
    events: AsyncGenerator[SonosEvent]
    event_url: str
    subscriptions: int


def _client_watch() -> _Watch:
    owner = SpeakerClient("192.168.1.10", port=1401)
    return _Watch(
        owner,
        owner.watch(services=(EventService.AV_TRANSPORT,), callback_host="127.0.0.1"),
        event_url="http://192.168.1.10:1401/MediaRenderer/AVTransport/Event",
        subscriptions=1,
    )


def _controller_watch_that_also_follows_group_changes() -> _Watch:
    owner = SonosController()
    return _Watch(
        owner,
        owner.watch(
            ip="192.168.1.10",
            services=(EventService.AV_TRANSPORT,),
            callback_host="127.0.0.1",
        ),
        event_url="http://192.168.1.10:1400/MediaRenderer/AVTransport/Event",
        subscriptions=2,
    )


@pytest.fixture(
    params=[_client_watch, _controller_watch_that_also_follows_group_changes],
    ids=["client", "controller"],
)
async def watch(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    fake_http: _FakeHttpClient,
) -> AsyncIterator[_Watch]:
    async def ungrouped_player(http, endpoint, service, *, action, args):
        assert action == "GetZoneGroupState"
        return {
            "ZoneGroupState": (
                '<ZoneGroup ID="k:1" Coordinator="k"><ZoneGroupMember UUID="k" '
                'Location="http://192.168.1.10:1400/xml/device_description.xml"/>'
                "</ZoneGroup>"
            )
        }

    monkeypatch.setattr(client_module, "soap_call", ungrouped_player)
    watch = request.param()
    async with watch.owner, contextlib.aclosing(watch.events):
        yield watch
    assert fake_http.closed


async def _assert_first_event_arrives(
    fake_http: _FakeHttpClient, watch: _Watch
) -> None:
    assert fake_http.requests == []
    first = asyncio.create_task(anext(watch.events))
    await _until(lambda: bool(fake_http.requests))
    _, url, headers = fake_http.requests[0]
    assert url == watch.event_url
    assert headers["TIMEOUT"] == "Second-300"
    await fake_http.notify(_zone_name_body("Kitchen"))
    event = await asyncio.wait_for(first, timeout=2)
    assert isinstance(event, AVTransportEvent)
    assert event.values == {"ZoneName": "Kitchen"}


def _assert_every_subscription_ended(fake_http: _FakeHttpClient, watch: _Watch) -> None:
    assert [method for method, _, _ in fake_http.requests] == [
        *["SUBSCRIBE"] * watch.subscriptions,
        *["UNSUBSCRIBE"] * watch.subscriptions,
    ]


async def test_closing_the_watch_unsubscribes(
    fake_http: _FakeHttpClient, watch: _Watch
) -> None:
    await _assert_first_event_arrives(fake_http, watch)

    await watch.events.aclose()

    _assert_every_subscription_ended(fake_http, watch)


async def test_closing_the_owner_ends_a_pending_watch(
    fake_http: _FakeHttpClient, watch: _Watch
) -> None:
    await _assert_first_event_arrives(fake_http, watch)
    pending = asyncio.create_task(anext(watch.events))
    await asyncio.sleep(0)
    assert not pending.done()

    await watch.owner.close()

    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending, timeout=2)
    _assert_every_subscription_ended(fake_http, watch)


async def test_cancelling_a_pending_watch_unsubscribes(
    fake_http: _FakeHttpClient, watch: _Watch
) -> None:
    await _assert_first_event_arrives(fake_http, watch)
    pending = asyncio.create_task(anext(watch.events))
    await asyncio.sleep(0)
    assert not pending.done()

    pending.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, timeout=2)
    _assert_every_subscription_ended(fake_http, watch)


def test_unknown_service_is_rejected_before_any_request(
    fake_http: _FakeHttpClient,
) -> None:
    with pytest.raises(InvalidArgumentError, match="unsupported event service"):
        EventSubscription("192.168.1.10", services=("nonexistent",))

    assert fake_http.requests == []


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
    monkeypatch.setattr(subscription_module, "_RENEW_INTERVAL_SECONDS", 0.01)
    fake_http.unimplemented = {"/HTControl/Event"}

    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.HT_CONTROL, EventService.AV_TRANSPORT),
    ):
        await _until(lambda: bool(fake_http.renewals))

    renewed = {url for _, url, _ in fake_http.renewals}
    assert renewed == {"http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"}


@pytest.mark.parametrize(
    "read_timeout", [True, False], ids=["read-timeout", "http-503"]
)
async def test_partial_start_retries_transport_on_current_coordinator(
    fake_http: _FakeHttpClient, fast_renewals: None, read_timeout: bool
) -> None:
    group = _Group()

    async def fail_once(url: str) -> None:
        if "AVTransport" in url:
            fake_http.before_subscribe = None
            group.coordinator = ("192.168.1.22", 1400)
            if read_timeout:
                raise httpx2.ReadTimeout("player unavailable")
            request = httpx2.Request("SUBSCRIBE", url)
            raise httpx2.HTTPStatusError(
                "player unavailable",
                request=request,
                response=httpx2.Response(503, request=request),
            )

    fake_http.before_subscribe = fail_once
    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT, EventService.RENDERING_CONTROL),
        locate_coordinator=group.locate,
    ) as subscription:
        lost = await asyncio.wait_for(anext(subscription), timeout=2)
        assert isinstance(lost, SubscriptionLost)
        assert lost.affected_services == (EventService.AV_TRANSPORT,)
        restored = await asyncio.wait_for(anext(subscription), timeout=2)
        assert isinstance(restored, SubscriptionRestored)
        assert restored.affected_services == lost.affected_services
        callback = fake_http.callback_for("192.168.1.22:1400/MediaRenderer/AVTransport")
        await fake_http.notify(_zone_name_body("Current"), callback)
        event = await asyncio.wait_for(anext(subscription), timeout=2)
        assert isinstance(event, AVTransportEvent)


async def test_subscriptions_are_renewed_before_they_lapse(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_RENEW_INTERVAL_SECONDS", 0.01)

    async with EventSubscription("192.168.1.10", services=(EventService.AV_TRANSPORT,)):
        await _until(lambda: bool(fake_http.renewals))

    _, url, headers = fake_http.renewals[0]
    assert url == "http://192.168.1.10:1400/MediaRenderer/AVTransport/Event"
    assert headers["SID"] == "uuid:sub-1"
    assert headers["TIMEOUT"] == "Second-300"
    assert "CALLBACK" not in headers


async def test_rejected_renewal_falls_back_to_a_fresh_subscription(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_RENEW_INTERVAL_SECONDS", 0.01)
    fake_http.renew_status = 412

    async with EventSubscription("192.168.1.10", services=(EventService.AV_TRANSPORT,)):
        await _until(lambda: bool(fake_http.renewals))
        await _until(lambda: fake_http.renewals[-1][2]["SID"] != "uuid:sub-1")
        _, _, headers = fake_http.renewals[-1]
        result = headers["SID"]
    assert result == "uuid:sub-2"


async def test_renewal_loop_survives_transport_errors_and_recovers(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        await _until(lambda: bool(fake_http.renewals))
        fake_http.failure = httpx2.ConnectError("network is unreachable")
        lost = await asyncio.wait_for(anext(subscription), timeout=2)

        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts + 2)

        fake_http.failure = None
        restored = await asyncio.wait_for(anext(subscription), timeout=2)

    assert isinstance(lost, SubscriptionLost)
    assert lost.affected_services == (EventService.AV_TRANSPORT,)
    assert "network is unreachable" in lost.error
    assert isinstance(restored, SubscriptionRestored)
    assert restored.affected_services == (EventService.AV_TRANSPORT,)


async def test_renewal_loop_survives_unexpected_errors(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        fake_http.failure = RuntimeError("something nobody expected")
        lost = await asyncio.wait_for(anext(subscription), timeout=2)
        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts + 2)
        fake_http.failure = None
        restored = await asyncio.wait_for(anext(subscription), timeout=2)
        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts)

    assert isinstance(lost, SubscriptionLost)
    assert isinstance(restored, SubscriptionRestored)


async def test_connection_loss_is_reported_once_per_outage(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        fake_http.failure = httpx2.ConnectError("network is unreachable")
        first = await asyncio.wait_for(anext(subscription), timeout=2)
        attempts = len(fake_http.renewals)
        await _until(lambda: len(fake_http.renewals) > attempts + 3)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(subscription), timeout=0.05)

    assert isinstance(first, SubscriptionLost)


async def test_callback_server_survives_a_truncated_request(
    fake_http: _FakeHttpClient,
) -> None:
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
        event = await asyncio.wait_for(anext(subscription), timeout=2)

    assert event.values == {"ZoneName": "Kitchen"}


async def test_unparsable_notify_is_acknowledged_and_skipped(
    fake_http: _FakeHttpClient,
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        response = await fake_http.notify(b"<not really xml")
        await fake_http.notify(_zone_name_body("Kitchen"))
        event = await asyncio.wait_for(anext(subscription), timeout=2)

    assert response.startswith(b"HTTP/1.1 200 OK")
    assert event.values == {"ZoneName": "Kitchen"}


def _zone_name_body(room: str) -> bytes:
    return (
        b'<e:propertyset xmlns:e="urn:schemas-upnp-org:event-1-0">'
        b"<e:property><ZoneName>" + room.encode() + b"</ZoneName></e:property>"
        b"</e:propertyset>"
    )


async def _until(condition: Callable[[], bool]) -> None:
    async def wait() -> None:
        while not condition():
            await asyncio.sleep(0.01)

    await asyncio.wait_for(wait(), timeout=2.0)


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


async def _subscribed(services: tuple[EventService, ...]) -> EventSubscription:
    subscription = EventSubscription("192.168.1.10", services=services)
    await subscription.start()
    return subscription


@pytest.mark.parametrize(
    ("request_head", "status"),
    [
        (b"NOTIFY /guessed HTTP/1.1\r\nContent-Length: 0", b"404"),
        (b"NOTIFY /guessed HTTP/1.1\r\nContent-Length: 99999999", b"413"),
    ],
)
async def test_callback_server_rejects_foreign_requests(
    fake_http: _FakeHttpClient, request_head: bytes, status: bytes
) -> None:
    async with EventSubscription(
        "192.168.1.10", services=(EventService.AV_TRANSPORT,)
    ) as subscription:
        reader, writer = await asyncio.open_connection(
            fake_http.callback.host, fake_http.callback.port
        )
        writer.write(request_head + b"\r\n\r\n")
        response = await asyncio.wait_for(reader.read(), timeout=2)
        writer.close()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(subscription), timeout=0.05)

    assert response.startswith(b"HTTP/1.1 " + status)


async def test_close_does_not_wait_for_an_idle_callback_connection(
    fake_http: _FakeHttpClient,
) -> None:
    subscription = await _subscribed((EventService.AV_TRANSPORT,))
    _, writer = await asyncio.open_connection(
        fake_http.callback.host, fake_http.callback.port
    )
    writer.write(b"NOTIFY /incomplete")
    await writer.drain()
    idle_connection_was_accepted_before = await fake_http.notify(b"")
    assert idle_connection_was_accepted_before

    await asyncio.wait_for(subscription.close(), timeout=2)
    writer.close()

    assert fake_http.closed


async def test_idle_callback_connection_times_out(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_CALLBACK_TIMEOUT_SECONDS", 0.01)
    async with EventSubscription("192.168.1.10", services=(EventService.AV_TRANSPORT,)):
        reader, writer = await asyncio.open_connection(
            fake_http.callback.host, fake_http.callback.port
        )
        response = await asyncio.wait_for(reader.read(), timeout=2)
        writer.close()

    assert response == b""


async def test_close_does_not_wait_for_an_unresponsive_player(
    fake_http: _FakeHttpClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subscription_module, "_UNSUBSCRIBE_TIMEOUT_SECONDS", 0.01)
    subscription = await _subscribed(tuple(EventService))
    fake_http.unresponsive = True

    await asyncio.wait_for(subscription.close(), timeout=2)

    methods = [method for method, _, _ in fake_http.requests]
    assert methods.count("UNSUBSCRIBE") == len(EventService)
    assert fake_http.closed


_COORDINATOR = ("192.168.1.11", 1400)
_NEXT_COORDINATOR = ("192.168.1.12", 1401)


class _Group:
    def __init__(self) -> None:
        self.coordinator = _COORDINATOR
        self.failures = 0
        self.failure: Exception = NetworkError("group is changing")
        self.lookups = 0

    async def locate(self) -> tuple[str, int]:
        self.lookups += 1
        if self.failures:
            self.failures -= 1
            raise self.failure
        return self.coordinator


@pytest.fixture
async def group_subscription(
    fake_http: _FakeHttpClient,
) -> AsyncIterator[tuple[_Group, EventSubscription]]:
    group = _Group()
    subscription = EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT, EventService.RENDERING_CONTROL),
        locate_coordinator=group.locate,
    )
    async with subscription:
        yield group, subscription


async def test_transport_events_come_from_the_coordinator(
    fake_http: _FakeHttpClient,
    group_subscription: tuple[_Group, EventSubscription],
) -> None:
    assert [url for _, url, _ in fake_http.requests] == [
        "http://192.168.1.11:1400/MediaRenderer/AVTransport/Event",
        "http://192.168.1.10:1400/MediaRenderer/RenderingControl/Event",
        "http://192.168.1.10:1400/ZoneGroupTopology/Event",
    ]


@pytest.mark.parametrize(
    ("failures", "failure"),
    [
        (0, NetworkError("unused")),
        (2, NetworkError("group is changing")),
        (2, RuntimeError("something nobody expected")),
    ],
    ids=["at-once", "after-network-errors", "after-unexpected-errors"],
)
async def test_transport_events_follow_the_coordinator(
    fake_http: _FakeHttpClient,
    monkeypatch: pytest.MonkeyPatch,
    group_subscription: tuple[_Group, EventSubscription],
    failures: int,
    failure: Exception,
) -> None:
    monkeypatch.setattr(subscription_module, "_RETRY_INTERVAL_SECONDS", 0.01)
    group, subscription = group_subscription
    previous = fake_http.callback_for("AVTransport")
    group.coordinator = _NEXT_COORDINATOR
    group.failures = failures
    group.failure = failure

    await fake_http.notify(
        _zone_name_body("Kitchen"), fake_http.callback_for("ZoneGroupTopology")
    )
    await _until(lambda: len(fake_http.requests) == 5)

    assert [(method, url) for method, url, _ in fake_http.requests[3:]] == [
        ("SUBSCRIBE", "http://192.168.1.12:1401/MediaRenderer/AVTransport/Event"),
        ("UNSUBSCRIBE", "http://192.168.1.11:1400/MediaRenderer/AVTransport/Event"),
    ]
    stale = await fake_http.notify(_zone_name_body("Stale"), previous)
    assert stale.startswith(b"HTTP/1.1 404")
    await fake_http.notify(
        _zone_name_body("Current"), fake_http.callback_for("192.168.1.12")
    )
    first_requested_event = await asyncio.wait_for(anext(subscription), timeout=2)
    assert first_requested_event.service == EventService.AV_TRANSPORT
    assert first_requested_event.values == {"ZoneName": "Current"}


async def test_unchanged_coordinator_keeps_its_subscription(
    fake_http: _FakeHttpClient,
    group_subscription: tuple[_Group, EventSubscription],
) -> None:
    group, _ = group_subscription
    topology = fake_http.callback_for("ZoneGroupTopology")
    assert group.lookups == 1

    await fake_http.notify(_zone_name_body("Kitchen"), topology)
    await _until(lambda: group.lookups == 2)
    await fake_http.notify(_zone_name_body("Kitchen"), topology)
    await _until(lambda: group.lookups == 3)

    assert len(fake_http.requests) == 3


async def test_room_services_do_not_look_for_a_coordinator(
    fake_http: _FakeHttpClient,
) -> None:
    group = _Group()
    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.RENDERING_CONTROL,),
        locate_coordinator=group.locate,
    ):
        urls = [url for _, url, _ in fake_http.requests]

    assert urls == ["http://192.168.1.10:1400/MediaRenderer/RenderingControl/Event"]


async def test_topology_events_arrive_when_requested(
    fake_http: _FakeHttpClient,
) -> None:
    group = _Group()
    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.QUEUE, EventService.ZONE_GROUP_TOPOLOGY),
        locate_coordinator=group.locate,
    ) as subscription:
        await fake_http.notify(
            _zone_name_body("Kitchen"), fake_http.callback_for("ZoneGroupTopology")
        )
        event = await asyncio.wait_for(anext(subscription), timeout=2)
        subscriptions = len(fake_http.requests)

    assert event.service == EventService.ZONE_GROUP_TOPOLOGY
    assert subscriptions == 2


async def test_lost_topology_tracking_is_not_a_lost_requested_service(
    fake_http: _FakeHttpClient, fast_renewals: None
) -> None:
    group = _Group()
    async with EventSubscription(
        "192.168.1.10",
        services=(EventService.AV_TRANSPORT,),
        locate_coordinator=group.locate,
    ) as subscription:
        fake_http.unimplemented = {"ZoneGroupTopology"}
        await _until(
            lambda: sum("ZoneGroup" in url for _, url, _ in fake_http.renewals) > 2
        )
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(anext(subscription), timeout=0.05)


@pytest.mark.parametrize(
    ("failure", "has_traceback"),
    [
        (NetworkError("group is changing"), False),
        (RuntimeError("something nobody expected"), True),
    ],
)
async def test_only_unexpected_errors_of_the_follower_log_a_traceback(
    fake_http: _FakeHttpClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    group_subscription: tuple[_Group, EventSubscription],
    failure: Exception,
    has_traceback: bool,
) -> None:
    monkeypatch.setattr(subscription_module, "_RETRY_INTERVAL_SECONDS", 0.01)
    group, _ = group_subscription
    group.failures = 1
    group.failure = failure

    await fake_http.notify(
        _zone_name_body("Kitchen"), fake_http.callback_for("ZoneGroupTopology")
    )
    await _until(lambda: group.lookups == 3)

    (record,) = caplog.records
    assert (record.exc_info is not None) is has_traceback
