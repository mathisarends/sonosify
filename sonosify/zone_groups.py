import itertools
from enum import StrEnum
from typing import NamedTuple
from urllib.parse import urlparse
from xml.etree import ElementTree

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .models import Group, SpeakerInfo
from .parsing import local_name


class Household(NamedTuple):
    speakers: tuple[SpeakerInfo, ...]
    groups: tuple[Group, ...]


class _ZoneTag(StrEnum):
    GROUP = "ZoneGroup"
    MEMBER = "ZoneGroupMember"


class _ZoneGroupAttributes(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    id: str = Field(alias="ID", min_length=1)
    coordinator_uid: str = Field(alias="Coordinator", min_length=1)


class _ZoneGroupMemberAttributes(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    uid: str = Field(alias="UUID", min_length=1)
    location: str = Field(alias="Location", min_length=1)
    zone_name: str = Field("", alias="ZoneName")
    invisible: bool = Field(default=False, alias="Invisible")


def parse_household(state: str, known: dict[str, SpeakerInfo]) -> Household | None:
    if not state:
        return None
    try:
        root = ElementTree.fromstring(state)
        groups = tuple(
            _parse_group(element, known)
            for element in root.iter()
            if local_name(element.tag) == _ZoneTag.GROUP
        )
    except (ElementTree.ParseError, ValidationError, ValueError):
        return None
    members = itertools.chain.from_iterable(group.members for group in groups)
    speakers = {speaker.uid: speaker for speaker in members}
    return Household(tuple(speakers.values()), groups)


def _parse_group(
    zone_group: ElementTree.Element, known: dict[str, SpeakerInfo]
) -> Group:
    group = _ZoneGroupAttributes.model_validate(zone_group.attrib)
    members = tuple(
        _parse_member(element, group.coordinator_uid, known)
        for element in zone_group
        if local_name(element.tag) == _ZoneTag.MEMBER
    )
    return Group(id=group.id, coordinator_uid=group.coordinator_uid, members=members)


def _parse_member(
    element: ElementTree.Element, coordinator_uid: str, known: dict[str, SpeakerInfo]
) -> SpeakerInfo:
    member = _ZoneGroupMemberAttributes.model_validate(element.attrib)
    location = urlparse(member.location)
    base = known.get(member.uid, SpeakerInfo(ip="", room_name=""))
    return SpeakerInfo(
        ip=location.hostname or base.ip,
        port=location.port or base.port,
        room_name=member.zone_name or base.room_name,
        uid=member.uid,
        zone_name=member.zone_name,
        coordinator_uid=coordinator_uid,
        is_coordinator=member.uid == coordinator_uid,
        invisible=member.invisible,
    )
