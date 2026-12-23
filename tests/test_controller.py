from __future__ import annotations

import asyncio
from collections.abc import Callable

import httpx2
import pytest

import sonosify.client as client_module
import sonosify.clip.player as player_module
import sonosify.controller as controller_module
from sonosify import (
    AudioClipOptions,
    DiscoveryError,
    EventService,
    InvalidArgumentError,
    LifecycleError,
    NetworkError,
    SonosController,
    SonosSystem,
    SpeakerClient,
    SpeakerInfo,
    UPnPError,
)


@pytest.fixture
def household(monkeypatch: pytest.MonkeyPatch) -> SonosSystem:
    system = SonosSystem(
        (
            SpeakerInfo(ip="192.168.1.10", room_name="Kitchen", uid="k"),
            SpeakerInfo(ip="192.168.1.11", room_name="Office", uid="o"),
        ),
        (),
    )

    async def discover(**kwargs: object) -> SonosSystem:
        return system

    monkeypatch.setattr(controller_module, "discover", discover)
    return system


def test_controller_configuration_is_read_only() -> None:
    controller = SonosController(timeout_seconds=3.0, discovery_timeout_seconds=1.5)
    assert controller.timeout_seconds == 3.0
    assert controller.discovery_timeout_seconds == 1.5
    assert controller.include_invisible is False
    assert controller.system is None
    with pytest.raises(AttributeError):
        controller.timeout_seconds = 5.0


@pytest.mark.parametrize("operation", ["speaker", "speakers", "discover", "play"])
async def test_controller_requires_context(operation: str) -> None:
    controller = SonosController()
    for _ in range(2):
        with pytest.raises(LifecycleError, match="async with SonosController"):
            await getattr(controller, operation)()
        async with controller:
            pass


async def test_speakers_and_aliases_share_lazy_discovery(
    monkeypatch: pytest.MonkeyPatch, household: SonosSystem
) -> None:
    calls: list[dict[str, object]] = []

    async def discover(**kwargs: object) -> SonosSystem:
        calls.append(kwargs)
        return household

    monkeypatch.setattr(controller_module, "discover", discover)

    async with SonosController(timeout_seconds=2, discovery_timeout_seconds=1) as sonos:
        assert calls == []
        kitchen, office = await sonos.speakers()
        assert await sonos.speaker("Kitchen") is kitchen
        assert await sonos.speaker("Office") is office
        assert await sonos.speaker("kitchen") is kitchen
        assert await sonos.speaker("Kitch") is kitchen
        assert await sonos.speaker(ip=kitchen.ip) is kitchen
        assert sonos.system is household
        assert not kitchen.is_closed
    assert kitchen.is_closed
    assert sonos.system is None
    assert calls == [
        {
            "timeout_seconds": 2,
            "discovery_timeout_seconds": 1,
            "include_invisible": False,
        }
    ]


async def test_direct_ip_skips_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    async def discover(**kwargs: object) -> SonosSystem:
        raise AssertionError("direct IP access must not discover")

    monkeypatch.setattr(controller_module, "discover", discover)

    async with SonosController() as sonos:
        client = await sonos.speaker(ip="192.168.1.10")
        assert client.ip == "192.168.1.10"
        assert sonos.system is None
        with pytest.raises(InvalidArgumentError, match="either"):
            await sonos.speaker("Kitchen", ip=client.ip)


async def test_refresh_updates_topology_and_replaces_changed_device(
    monkeypatch: pytest.MonkeyPatch, household: SonosSystem
) -> None:
    refreshed = SonosSystem(
        (SpeakerInfo(ip="192.168.1.10", room_name="Dining", uid="new"),), ()
    )

    async def discover(**kwargs: object) -> SonosSystem:
        return refreshed

    async with SonosController() as sonos:
        first = await sonos.speaker("Kitchen")
        monkeypatch.setattr(controller_module, "discover", discover)
        assert await sonos.discover() is refreshed
        (second,) = await sonos.speakers()
        assert await sonos.speaker("Dining") is second
        assert second is not first
        assert first.is_closed
        assert second.uid == "new"
        await second.close()
        replacement = await sonos.speaker("Dining")
        assert replacement is not second
        assert not replacement.is_closed


async def test_failed_refresh_preserves_cached_topology(
    monkeypatch: pytest.MonkeyPatch, household: SonosSystem
) -> None:
    async def discover(**kwargs: object) -> SonosSystem:
        raise DiscoveryError("unavailable")

    async with SonosController() as sonos:
        first = await sonos.speaker("Kitchen")
        monkeypatch.setattr(controller_module, "discover", discover)
        with pytest.raises(DiscoveryError):
            await sonos.discover()
        assert sonos.system is household
        assert await sonos.speaker("Kitchen") is first


async def test_shortcuts_reuse_clients_and_target_room_volume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = SonosSystem(
        (
            SpeakerInfo(ip="192.168.1.10", room_name="Kitchen", uid="k", port=1401),
            SpeakerInfo(
                ip="192.168.1.11", room_name="Office", uid="o", coordinator_uid="k"
            ),
        ),
        (),
    )
    calls: list[tuple[httpx2.AsyncClient, str, str, dict[str, object]]] = []

    async def discover(**kwargs: object) -> SonosSystem:
        return system

    async def soap(http, endpoint, service, action, args):
        assert not http.is_closed
        calls.append((http, endpoint, action, args))
        return {}

    monkeypatch.setattr(controller_module, "discover", discover)
    monkeypatch.setattr(client_module, "soap_call", soap)

    async with SonosController(timeout_seconds=3) as sonos:
        kitchen = await sonos.speaker("Kitchen")
        await sonos.play("Office")
        await sonos.pause("Kitchen")
        await sonos.stop("Kitchen")
        await sonos.set_volume(30, "Office")
        office = await sonos.speaker("Office")
        assert office.ip == "192.168.1.11"
        assert not kitchen.is_closed and not office.is_closed
        assert kitchen.port == 1401
        assert len({id(call[0]) for call in calls}) == 1
        assert calls[0][0].timeout.connect == 3
    assert kitchen.is_closed and office.is_closed
    assert calls[0][0].is_closed
    assert [call[2] for call in calls] == ["Play", "Pause", "Stop", "SetVolume"]
    assert all("192.168.1.10:1401" in call[1] for call in calls[:3])
    assert "192.168.1.11:1400" in calls[3][1]
    assert calls[3][3]["DesiredVolume"] == "30"


async def test_concurrent_first_lookups_share_discovery(
    monkeypatch: pytest.MonkeyPatch,
    household: SonosSystem,
    spawn: Callable[..., asyncio.Task[object]],
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def discover(**kwargs: object) -> SonosSystem:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return household

    monkeypatch.setattr(controller_module, "discover", discover)
    async with SonosController() as sonos:
        kitchen = spawn(sonos.speaker("Kitchen"))
        await asyncio.wait_for(started.wait(), timeout=1)
        pending = asyncio.gather(
            kitchen,
            spawn(sonos.speaker("Office")),
            spawn(sonos.speaker("Kitchen")),
            spawn(sonos.speakers()),
        )
        release.set()
        first, office, repeated, speakers = await asyncio.wait_for(pending, timeout=1)
        assert first is repeated
        assert office.ip == "192.168.1.11"
        assert speakers == (first, office)
        assert calls == 1


async def test_failed_discovery_fails_every_waiting_lookup_and_can_retry(
    monkeypatch: pytest.MonkeyPatch,
    household: SonosSystem,
    spawn: Callable[..., asyncio.Task[SpeakerClient]],
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def discover(**kwargs: object) -> SonosSystem:
        nonlocal calls
        calls += 1
        if calls == 1:
            started.set()
            await release.wait()
            raise DiscoveryError("temporarily unavailable")
        return household

    monkeypatch.setattr(controller_module, "discover", discover)
    async with SonosController() as sonos:
        first = spawn(sonos.speaker("Kitchen"))
        await asyncio.wait_for(started.wait(), timeout=1)
        second = spawn(sonos.speaker("Kitchen"))
        release.set()
        with pytest.raises(DiscoveryError):
            await asyncio.wait_for(first, timeout=1)
        with pytest.raises(DiscoveryError):
            await asyncio.wait_for(second, timeout=1)
        client = await sonos.speaker("Kitchen")

    assert client.ip == "192.168.1.10"
    assert calls == 2


async def test_cancelled_lookup_does_not_cancel_the_shared_discovery(
    monkeypatch: pytest.MonkeyPatch,
    household: SonosSystem,
    spawn: Callable[..., asyncio.Task[SpeakerClient]],
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    calls = 0

    async def discover(**kwargs: object) -> SonosSystem:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return household

    monkeypatch.setattr(controller_module, "discover", discover)
    async with SonosController() as sonos:
        first = spawn(sonos.speaker("Kitchen"))
        await asyncio.wait_for(started.wait(), timeout=1)
        second = spawn(sonos.speaker("Kitchen"))
        first.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(first, timeout=1)
        client = await asyncio.wait_for(second, timeout=1)

    assert client.ip == "192.168.1.10"
    assert calls == 1


async def test_controller_reentry_and_nested_context(household: SonosSystem) -> None:
    controller = SonosController()
    async with controller:
        first = await controller.speaker("Kitchen")
        with pytest.raises(LifecycleError, match="already open"):
            async with controller:
                pass
        assert not first.is_closed
    assert first.is_closed and first._http.is_closed
    await controller.close()
    async with controller:
        second = await controller.speaker("Kitchen")
        assert second is not first
        assert second._http is not first._http
    assert second.is_closed and second._http.is_closed


async def test_controller_closes_all_resources_even_when_cleanup_fails(
    monkeypatch: pytest.MonkeyPatch, household: SonosSystem
) -> None:
    closed: list[str] = []

    async def close(websocket: object) -> None:
        closed.append("websocket")
        if len(closed) == 1:
            raise RuntimeError("cleanup failed")

    monkeypatch.setattr(player_module.AudioClipWebSocket, "close", close)

    with pytest.raises(RuntimeError, match="cleanup failed"):
        async with SonosController() as sonos:
            first = await sonos.speaker("Kitchen")
            second = await sonos.speaker("Office")
    assert first.is_closed and second.is_closed
    assert first._http.is_closed
    assert len(closed) == 2
    await sonos.close()


async def test_controller_closes_clients_on_body_error() -> None:
    with pytest.raises(RuntimeError, match="command failed"):
        async with SonosController() as sonos:
            client = await sonos.speaker(ip="192.168.1.10")
            raise RuntimeError("command failed")
    assert client.is_closed and client._http.is_closed


@pytest.fixture
def clip_players(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    players: list[str] = []

    async def command(self, header, options=None):
        players.append(header["playerId"])
        return {"id": "clip-1", "name": "test", "appId": "test"}

    monkeypatch.setattr(player_module.AudioClipWebSocket, "send_command", command)
    return players


async def test_room_handles_route_transport_but_keep_volume_clips_and_grouping_local(
    monkeypatch: pytest.MonkeyPatch, clip_players: list[str]
) -> None:
    kitchen = SpeakerInfo(ip="192.168.1.10", room_name="Kitchen", uid="k")
    office = SpeakerInfo(
        ip="192.168.1.11", room_name="Office", uid="o", coordinator_uid="k"
    )
    systems = [
        SonosSystem((kitchen, office), ()),
        SonosSystem((kitchen, office.model_copy(update={"coordinator_uid": "o"})), ()),
    ]
    calls: list[tuple[str, str, dict[str, object]]] = []

    async def discover(**kwargs: object) -> SonosSystem:
        return systems.pop(0)

    async def soap(http, endpoint, service, action, args):
        calls.append((endpoint, action, args))
        if action == "AddURIToQueue":
            return {"FirstTrackNumberEnqueued": "1"}
        return {}

    monkeypatch.setattr(controller_module, "discover", discover)
    monkeypatch.setattr(client_module, "soap_call", soap)

    async with SonosController() as sonos:
        room = await sonos.speaker("Office")
        assert room.ip == office.ip and room.uid == office.uid
        assert await sonos.speaker(ip=office.ip) is room
        await room.enqueue_uri("http://example.test/song", play=True)
        assert all(kitchen.ip in endpoint for endpoint, _, _ in calls)
        assert calls[1][2]["CurrentURI"] == "x-rincon-queue:k#0"
        calls.clear()
        await room.set_volume(20)
        await room.play_audio_clip(options=AudioClipOptions(app_id="test"))
        await room.join(kitchen)
        await room.unjoin()
        assert all(office.ip in endpoint for endpoint, _, _ in calls)
        assert clip_players == ["o"]
        calls.clear()
        await room.set_group_volume(25)
        assert [(endpoint.split("/")[2], action) for endpoint, action, _ in calls] == [
            (f"{office.ip}:1400", "GetZoneGroupState"),
            (f"{kitchen.ip}:1400", "SetGroupVolume"),
        ]
        await sonos.discover()
        calls.clear()
        await room.play()
        assert office.ip in calls[0][0]


async def test_pending_discovery_does_not_block_direct_access_and_is_cancelled_on_close(
    monkeypatch: pytest.MonkeyPatch, household: SonosSystem
) -> None:
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def discover(**kwargs: object) -> SonosSystem:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        return household

    monkeypatch.setattr(controller_module, "discover", discover)
    sonos = SonosController()
    async with sonos:
        pending = asyncio.create_task(sonos.speakers())
        await asyncio.wait_for(started.wait(), timeout=1)
        direct = await asyncio.wait_for(sonos.speaker(ip="192.168.1.20"), timeout=1)
        assert direct.ip == "192.168.1.20"
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, timeout=1)
    assert cancelled.is_set() and direct.is_closed
    assert sonos.system is None


async def test_pending_subscription_does_not_block_lookups_and_is_cancelled_on_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def request(
        client: httpx2.AsyncClient, method: str, url: str, **kwargs: object
    ) -> httpx2.Response:
        assert method == "SUBSCRIBE"
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("subscription never started")

    monkeypatch.setattr(httpx2.AsyncClient, "request", request)

    async with SonosController() as sonos:
        events = sonos.watch(
            ip="192.168.1.10",
            services=(EventService.RENDERING_CONTROL,),
            callback_host="127.0.0.1",
        )
        pending = asyncio.create_task(anext(events))
        await asyncio.wait_for(started.wait(), timeout=1)
        direct = await asyncio.wait_for(sonos.speaker(ip="192.168.1.20"), timeout=1)
        assert not direct.is_closed
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(pending, timeout=1)
    assert cancelled.is_set()


class _Players:
    def __init__(self) -> None:
        self.kitchen = SpeakerInfo(ip="192.168.1.10", room_name="Kitchen", uid="k")
        self.office = SpeakerInfo(
            ip="192.168.1.11", room_name="Office", uid="o", coordinator_uid="k"
        )
        self.office_coordinator = "k"
        self.office_name = "Office"
        self.failure: Exception | None = None
        self.read: asyncio.Event | None = None
        self.reading_topology = asyncio.Event()
        self.calls: list[tuple[str, str]] = []

    @property
    def topology_reads(self) -> int:
        return sum(action == "GetZoneGroupState" for _, action in self.calls)

    async def discover(self, **kwargs: object) -> SonosSystem:
        return SonosSystem((self.kitchen, self.office), ())

    async def soap(self, http, endpoint, service, action, args) -> dict[str, str]:
        self.calls.append((httpx2.URL(endpoint).host, action))
        if action != "GetZoneGroupState":
            return {}
        self.reading_topology.set()
        if self.read is not None:
            await self.read.wait()
        if self.failure is not None:
            raise self.failure
        return {"ZoneGroupState": self._zone_group_state()}

    def _zone_group_state(self) -> str:
        members = {"k": "", "o": ""}
        for player, coordinator, name in (
            (self.kitchen, "k", "Kitchen"),
            (self.office, self.office_coordinator, self.office_name),
        ):
            members[coordinator] += (
                f'<ZoneGroupMember UUID="{player.uid}" ZoneName="{name}" '
                f'Location="http://{player.ip}:1400/xml/device_description.xml"/>'
            )
        groups = "".join(
            f'<ZoneGroup Coordinator="{uid}" ID="{uid}:1">{xml}</ZoneGroup>'
            for uid, xml in members.items()
            if xml
        )
        return f"<ZoneGroupState><ZoneGroups>{groups}</ZoneGroups></ZoneGroupState>"


@pytest.fixture
def players(monkeypatch: pytest.MonkeyPatch) -> _Players:
    players = _Players()
    monkeypatch.setattr(controller_module, "discover", players.discover)
    monkeypatch.setattr(client_module, "soap_call", players.soap)
    return players


@pytest.fixture
def expired_topology(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(controller_module, "_TOPOLOGY_MAX_AGE_SECONDS", 0.0)


async def test_direct_ip_routes_group_commands_without_discovery(
    players: _Players,
) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker(ip=players.office.ip)
        await office.set_volume(10)
        await office.pause()
        assert sonos.system is None

    assert players.calls == [
        (players.office.ip, "SetVolume"),
        (players.office.ip, "GetZoneGroupState"),
        (players.kitchen.ip, "Pause"),
    ]


@pytest.mark.parametrize("discover_first", [False, True])
async def test_direct_ip_client_receives_discovered_identity(
    players: _Players, discover_first: bool
) -> None:
    async with SonosController() as sonos:
        if discover_first:
            await sonos.discover()
        office = await sonos.speaker(ip=players.office.ip)
        if not discover_first:
            await sonos.discover()
        assert office is await sonos.speaker("Office")
        assert office.uid == players.office.uid
        assert office.room_name == players.office.room_name
        await office.tv()
        assert players.calls[-1] == (players.kitchen.ip, "Play")


async def test_fresh_topology_is_not_read_again(players: _Players) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        await office.pause()
        await office.play()

    assert players.calls == [
        (players.kitchen.ip, "Pause"),
        (players.kitchen.ip, "Play"),
    ]


async def test_external_group_change_redirects_transport(
    players: _Players, expired_topology: None
) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        players.office_coordinator = "o"
        players.office_name = "Study"
        await office.pause()
        assert sonos.system.find("Study").coordinator_uid == "o"
        assert office.room_name == "Study"

    assert players.calls == [
        (players.office.ip, "GetZoneGroupState"),
        (players.office.ip, "Pause"),
    ]


async def test_concurrent_commands_share_one_topology_read(players: _Players) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        await office.unjoin()
        players.office_coordinator = "o"
        await asyncio.gather(office.play(), office.next(), office.get_group_volume())

    assert players.topology_reads == 1
    assert {host for host, _ in players.calls} == {players.office.ip}


async def test_regrouping_expires_the_topology(players: _Players) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        players.office_coordinator = "o"
        await office.unjoin()
        await office.play()

    assert players.calls[-1] == (players.office.ip, "Play")


async def test_regrouping_expires_the_topology_even_if_its_response_is_lost(
    players: _Players, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def soap(http, endpoint, service, action, args) -> dict[str, str]:
        response = await players.soap(http, endpoint, service, action, args)
        if action == "BecomeCoordinatorOfStandaloneGroup":
            raise NetworkError("response lost")
        return response

    monkeypatch.setattr(client_module, "soap_call", soap)

    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        players.office_coordinator = "o"
        with pytest.raises(NetworkError):
            await office.unjoin()
        await office.play()

    assert players.calls[-1] == (players.office.ip, "Play")


async def test_group_change_during_a_topology_read_expires_its_result(
    players: _Players,
) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        await office.unjoin()
        players.read = asyncio.Event()
        async with asyncio.timeout(1):
            pending = asyncio.create_task(office.play())
            await players.reading_topology.wait()
            await office.unjoin()
            players.read.set()
            await pending
        players.office_coordinator = "o"
        await office.pause()

    assert players.calls[-1] == (players.office.ip, "Pause")


async def test_discovery_supersedes_an_inflight_topology_read(
    players: _Players, monkeypatch: pytest.MonkeyPatch, expired_topology: None
) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        players.read = asyncio.Event()
        async with asyncio.timeout(2):
            pending = asyncio.create_task(office.pause())
            await players.reading_topology.wait()
            standalone = players.office.model_copy(update={"coordinator_uid": "o"})
            discovered = SonosSystem((players.kitchen, standalone), ())

            async def discover(**kwargs: object) -> SonosSystem:
                return discovered

            monkeypatch.setattr(controller_module, "discover", discover)
            await sonos.discover()
            players.read.set()
            await pending
        assert sonos.system is discovered
        assert players.calls[-1] == (office.ip, "Pause")


async def test_unreachable_room_does_not_send_commands_elsewhere(
    players: _Players, expired_topology: None
) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        players.failure = NetworkError("unreachable")
        with pytest.raises(NetworkError):
            await office.pause()

    assert players.calls == [(players.office.ip, "GetZoneGroupState")]


async def test_unreadable_topology_keeps_the_known_one(
    players: _Players, expired_topology: None
) -> None:
    async with SonosController() as sonos:
        office = await sonos.speaker("Office")
        players.failure = UPnPError("501", "Action Failed")
        await office.pause()

    assert players.calls[-1] == (players.kitchen.ip, "Pause")
