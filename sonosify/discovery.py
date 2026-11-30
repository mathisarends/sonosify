import asyncio
from collections.abc import Iterable
from enum import StrEnum
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx2

from .client import DEFAULT_TIMEOUT_SECONDS, SpeakerClient
from .errors import DiscoveryError
from .models import Group, SpeakerInfo
from .parsing import _element_text, _find_element
from .ssdp import _find_player_locations
from .topology import SonosSystem
from .zone_groups import _Household, _parse_household

_DEFAULT_DISCOVERY_TIMEOUT_SECONDS = 2.0
_UUID_PREFIX = "uuid:"


class _DeviceTag(StrEnum):
    DEVICE = "device"
    ROOM_NAME = "roomName"
    FRIENDLY_NAME = "friendlyName"
    UDN = "UDN"


async def discover(
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    discovery_timeout_seconds: float = _DEFAULT_DISCOVERY_TIMEOUT_SECONDS,
    include_invisible: bool = False,
) -> SonosSystem:
    locations = await asyncio.to_thread(
        _find_player_locations, discovery_timeout_seconds
    )
    if not locations:
        raise DiscoveryError("no Sonos speakers discovered via SSDP")

    speakers = await _speakers_from_locations(locations, timeout_seconds)
    if not speakers:
        raise DiscoveryError(
            "Sonos speakers responded but no device metadata could be parsed"
        )

    household = await _query_household(speakers, timeout_seconds)
    if household is None:
        household = _Household(speakers, _groups_from_speakers(speakers))
    return _system(household, timeout_seconds, include_invisible=include_invisible)


async def _regrouped(
    system: SonosSystem, client: SpeakerClient, *, include_invisible: bool
) -> SonosSystem | None:
    """Read the current topology from one player, without searching the network."""
    state = await client.get_zone_group_state()
    household = _parse_household(state, _by_uid(system.speakers))
    if household is None:
        return None
    return _system(
        household, system.timeout_seconds, include_invisible=include_invisible
    )


def _system(
    household: _Household, timeout_seconds: float, *, include_invisible: bool
) -> SonosSystem:
    if not include_invisible:
        household = _without_invisible(household)
    return SonosSystem(household.speakers, household.groups, timeout_seconds)


def _by_uid(speakers: tuple[SpeakerInfo, ...]) -> dict[str, SpeakerInfo]:
    return {speaker.uid: speaker for speaker in speakers if speaker.uid}


async def _speakers_from_locations(
    locations: Iterable[str], timeout_seconds: float
) -> tuple[SpeakerInfo, ...]:
    async with httpx2.AsyncClient(timeout=timeout_seconds) as client:
        tasks = [_speaker_from_location(client, location) for location in locations]
        results = await asyncio.gather(*tasks)
    speakers = {
        speaker.uid or speaker.ip: speaker for speaker in results if speaker is not None
    }
    return tuple(speakers.values())


async def _speaker_from_location(
    client: httpx2.AsyncClient, location: str
) -> SpeakerInfo | None:
    try:
        response = await client.get(location)
        response.raise_for_status()
        return _speaker_from_device_xml(location, response.text)
    except (httpx2.HTTPError, ElementTree.ParseError, ValueError):
        return None


def _speaker_from_device_xml(location: str, xml_text: str) -> SpeakerInfo:
    parsed = urlparse(location)
    root = ElementTree.fromstring(xml_text)
    device = _find_element(root, _DeviceTag.DEVICE)
    if device is None:
        device = root
    room = _element_text(device, _DeviceTag.ROOM_NAME) or _element_text(
        device, _DeviceTag.FRIENDLY_NAME
    )
    uid = _element_text(device, _DeviceTag.UDN).removeprefix(_UUID_PREFIX)
    return SpeakerInfo(
        ip=parsed.hostname or "", port=parsed.port or 1400, room_name=room, uid=uid
    )


async def _query_household(
    speakers: tuple[SpeakerInfo, ...], timeout_seconds: float
) -> _Household | None:
    by_uid = _by_uid(speakers)
    for speaker in speakers:
        try:
            async with SpeakerClient.from_speaker(
                speaker, timeout_seconds=timeout_seconds
            ) as client:
                state = await client.get_zone_group_state()
        except Exception:
            # Any player knows the whole household, so one that fails is skipped.
            continue
        household = _parse_household(state, by_uid)
        if household is not None:
            return household
    return None


def _without_invisible(household: _Household) -> _Household:
    speakers = tuple(s for s in household.speakers if not s.invisible)
    groups = tuple(
        Group(
            id=group.id,
            coordinator_uid=group.coordinator_uid,
            members=tuple(s for s in group.members if not s.invisible),
        )
        for group in household.groups
        if any(not s.invisible for s in group.members)
    )
    return _Household(speakers, groups)


def _groups_from_speakers(speakers: tuple[SpeakerInfo, ...]) -> tuple[Group, ...]:
    return tuple(
        Group(
            id=speaker.uid or speaker.ip,
            coordinator_uid=speaker.uid,
            members=(speaker,),
        )
        for speaker in speakers
    )
