from enum import StrEnum
from typing import Annotated

from pydantic import BeforeValidator

from ..models import PlayMode, TransportState

_UPNP_ALIAS_WORDS = {
    "av": "AV",
    "ht": "HT",
    "id": "ID",
    "ids": "IDs",
    "idx": "IDX",
    "ir": "IR",
    "ssid": "SSID",
    "tos": "TOS",
    "uri": "URI",
    "uuid": "UUID",
    "uuids": "UUIDs",
}
_NON_UPNP_EVENT_FIELDS = frozenset(
    {
        "affected_services",
        "enqueued_track",
        "error",
        "next_track",
        "sequence",
        "service",
        "sid",
        "track",
        "values",
    }
)


def _upnp_alias(name: str) -> str:
    if name in _NON_UPNP_EVENT_FIELDS:
        return name
    return "".join(
        _UPNP_ALIAS_WORDS.get(part, part.capitalize()) for part in name.split("_")
    )


def _number(value: object) -> object:
    if not isinstance(value, str):
        return value
    return int(value) if value.lstrip("-").isdigit() else None


def _flag(value: object) -> object:
    if not isinstance(value, str):
        return value
    return {"1": True, "true": True, "0": False, "false": False}.get(value.casefold())


def _csv(value: object) -> object:
    if not isinstance(value, str):
        return value
    return tuple(part.strip() for part in value.split(",") if part.strip())


def _enum_or_none[E: StrEnum](enum: type[E]) -> BeforeValidator:
    """UPnP players emit values outside the documented range; never reject them."""

    def coerce(value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            return enum(value)
        except ValueError:
            return None

    return BeforeValidator(coerce)


type _Number = Annotated[int | None, BeforeValidator(_number)]
type _Flag = Annotated[bool | None, BeforeValidator(_flag)]
type _CSV = Annotated[tuple[str, ...], BeforeValidator(_csv)]
type _State = Annotated[TransportState | None, _enum_or_none(TransportState)]
type _PlayMode = Annotated[PlayMode | None, _enum_or_none(PlayMode)]
