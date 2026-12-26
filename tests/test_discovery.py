from __future__ import annotations

from html import escape

import httpx2
import pytest

import sonosify.discovery as discovery_module
from sonosify import DiscoveryError, SonosSystem, discover

_KITCHEN_XML = (
    '<root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
    "<roomName>Kitchen</roomName><UDN>uuid:RINCON_KITCHEN</UDN>"
    "</device></root>"
)
_OFFICE_XML = (
    '<root xmlns="urn:schemas-upnp-org:device-1-0"><device>'
    "<roomName>Office</roomName><UDN>uuid:RINCON_OFFICE</UDN>"
    "</device></root>"
)


def _zone_group_state(*, invisible_office: bool = False) -> str:
    invisible = "1" if invisible_office else "0"
    return (
        "<ZoneGroupState><ZoneGroups>"
        '<ZoneGroup Coordinator="RINCON_KITCHEN" ID="RINCON_KITCHEN:1">'
        '<ZoneGroupMember UUID="RINCON_KITCHEN" '
        'Location="http://192.168.1.10:1400/xml/device.xml" ZoneName="Kitchen"/>'
        f'<ZoneGroupMember UUID="RINCON_OFFICE" Invisible="{invisible}" '
        'Location="http://192.168.1.11:1400/xml/device.xml" ZoneName="Office"/>'
        "</ZoneGroup>"
        "</ZoneGroups></ZoneGroupState>"
    )


def _soap_response(body: str) -> str:
    return (
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/">'
        f"<s:Body>{body}</s:Body></s:Envelope>"
    )


class _FakeAsyncClient:
    def __init__(self, handler, **kwargs: object) -> None:
        self._handler = handler

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def aclose(self) -> None:
        return None

    async def get(self, url: str, **kwargs: object) -> httpx2.Response:
        response = self._handler("GET", url, None)
        response.request = httpx2.Request("GET", url)
        return response

    async def post(
        self, url: str, *, content: str, **kwargs: object
    ) -> httpx2.Response:
        response = self._handler("POST", url, content)
        response.request = httpx2.Request("POST", url)
        return response


def _install_fake_network(
    monkeypatch: pytest.MonkeyPatch,
    *,
    locations: set[str],
    device_xml: dict[str, str],
    zone_group_state: str | Exception | None,
) -> None:
    def find_player_locations(timeout_seconds: float) -> set[str]:
        return locations

    def handler(method: str, url: str, body: str | None) -> httpx2.Response:
        if method == "GET":
            return httpx2.Response(200, text=device_xml[url])
        assert zone_group_state is not None, "unexpected SOAP call"
        if isinstance(zone_group_state, Exception):
            raise zone_group_state
        response_body = (
            '<u:GetZoneGroupStateResponse xmlns:u="urn:schemas-upnp-org:'
            'service:ZoneGroupTopology:1">'
            f"<ZoneGroupState>{escape(zone_group_state)}</ZoneGroupState>"
            "</u:GetZoneGroupStateResponse>"
        )
        return httpx2.Response(200, text=_soap_response(response_body))

    monkeypatch.setattr(
        discovery_module, "find_player_locations", find_player_locations
    )
    monkeypatch.setattr(
        discovery_module.httpx2,
        "AsyncClient",
        lambda **kwargs: _FakeAsyncClient(handler, **kwargs),
    )


async def test_discover_raises_when_no_ssdp_responses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_network(
        monkeypatch, locations=set(), device_xml={}, zone_group_state=None
    )

    with pytest.raises(DiscoveryError, match="no Sonos speakers discovered"):
        await discover()


async def test_discover_raises_when_device_xml_unparseable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_network(
        monkeypatch,
        locations={"http://192.168.1.10:1400/xml/device.xml"},
        device_xml={"http://192.168.1.10:1400/xml/device.xml": "not xml"},
        zone_group_state=None,
    )

    with pytest.raises(DiscoveryError, match="no device metadata"):
        await discover()


async def test_discover_builds_system_from_topology(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    locations = {
        "http://192.168.1.10:1400/xml/device.xml",
        "http://192.168.1.11:1400/xml/device.xml",
    }
    device_xml = {
        "http://192.168.1.10:1400/xml/device.xml": _KITCHEN_XML,
        "http://192.168.1.11:1400/xml/device.xml": _OFFICE_XML,
    }
    _install_fake_network(
        monkeypatch,
        locations=locations,
        device_xml=device_xml,
        zone_group_state=_zone_group_state(),
    )

    system = await discover()

    assert {speaker.room_name for speaker in system.speakers} == {"Kitchen", "Office"}
    assert len(system.groups) == 1
    group = system.groups[0]
    assert group.coordinator is not None
    assert group.coordinator.room_name == "Kitchen"


async def test_discover_falls_back_to_one_group_per_speaker_without_topology(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    locations = {"http://192.168.1.10:1400/xml/device.xml"}
    device_xml = {"http://192.168.1.10:1400/xml/device.xml": _KITCHEN_XML}
    _install_fake_network(
        monkeypatch, locations=locations, device_xml=device_xml, zone_group_state=""
    )

    system = await discover()

    assert len(system.speakers) == 1
    assert len(system.groups) == 1
    assert system.groups[0].coordinator_uid == "RINCON_KITCHEN"


async def test_discover_excludes_invisible_speakers_by_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    locations = {
        "http://192.168.1.10:1400/xml/device.xml",
        "http://192.168.1.11:1400/xml/device.xml",
    }
    device_xml = {
        "http://192.168.1.10:1400/xml/device.xml": _KITCHEN_XML,
        "http://192.168.1.11:1400/xml/device.xml": _OFFICE_XML,
    }
    _install_fake_network(
        monkeypatch,
        locations=locations,
        device_xml=device_xml,
        zone_group_state=_zone_group_state(invisible_office=True),
    )

    system = await discover()
    assert {speaker.room_name for speaker in system.speakers} == {"Kitchen"}

    system_with_invisible = await discover(include_invisible=True)
    assert {speaker.room_name for speaker in system_with_invisible.speakers} == {
        "Kitchen",
        "Office",
    }


def _household(*members: str, attributes: str = 'ID="group-1" Coordinator="k"') -> str:
    return (
        f"<ZoneGroupState><ZoneGroups><ZoneGroup {attributes}>"
        f"{''.join(members)}"
        "</ZoneGroup></ZoneGroups></ZoneGroupState>"
    )


async def _discover_kitchen(
    monkeypatch: pytest.MonkeyPatch,
    zone_group_state: str | Exception,
    *,
    device_xml: str = _KITCHEN_XML,
) -> SonosSystem:
    location = "http://192.168.1.10:1400/xml/device.xml"
    _install_fake_network(
        monkeypatch,
        locations={location},
        device_xml={location: device_xml},
        zone_group_state=zone_group_state,
    )
    return await discover()


@pytest.mark.parametrize(
    "zone_group_state",
    [
        "not xml",
        _household(
            '<ZoneGroupMember UUID="k" Location="http://192.168.1.10:1400"/>',
            attributes='ID="group-1"',
        ),
        _household('<ZoneGroupMember Location="http://192.168.1.10:1400"/>'),
        _household('<ZoneGroupMember UUID="k" Location="http://192.168.1.10:bad"/>'),
        httpx2.ConnectError("connection refused"),
    ],
    ids=["no-xml", "no-coordinator", "no-uuid", "bad-port", "unreachable"],
)
async def test_discover_falls_back_to_single_groups_on_unusable_topology(
    monkeypatch: pytest.MonkeyPatch, zone_group_state: str | Exception
) -> None:
    system = await _discover_kitchen(monkeypatch, zone_group_state)

    assert [speaker.room_name for speaker in system.speakers] == ["Kitchen"]
    assert [group.id for group in system.groups] == ["RINCON_KITCHEN"]


async def test_discover_does_not_hide_a_defect_as_an_unreachable_player(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(RuntimeError, match="something nobody expected"):
        await _discover_kitchen(monkeypatch, RuntimeError("something nobody expected"))


async def test_discover_ignores_children_that_are_no_group_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _household(
        "<Satellite/>",
        '<ZoneGroupMember UUID="k" Location="http://192.168.1.10:1400/x.xml"/>',
    )

    system = await _discover_kitchen(monkeypatch, state)

    assert [speaker.uid for speaker in system.speakers] == ["k"]
    assert system.groups[0].members == system.speakers


async def test_discover_completes_topology_from_the_device_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _household(
        '<ZoneGroupMember UUID="RINCON_KITCHEN" Location="unknown"/>',
        attributes='ID="group-1" Coordinator="RINCON_KITCHEN"',
    )

    system = await _discover_kitchen(monkeypatch, state)

    (speaker,) = system.speakers
    assert (speaker.ip, speaker.port) == ("192.168.1.10", 1400)
    assert speaker.room_name == "Kitchen"
    assert speaker.is_coordinator


async def test_discover_reads_device_descriptions_without_device_element(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_xml = (
        '<root xmlns="urn:schemas-upnp-org:device-1-0">'
        "<roomName>Kitchen</roomName><UDN>uuid:RINCON_KITCHEN</UDN></root>"
    )

    system = await _discover_kitchen(monkeypatch, "", device_xml=device_xml)

    (speaker,) = system.speakers
    assert speaker.room_name == "Kitchen"
    assert speaker.uid == "RINCON_KITCHEN"
