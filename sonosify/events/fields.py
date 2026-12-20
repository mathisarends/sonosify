from enum import StrEnum

from pydantic import BeforeValidator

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


def upnp_alias(name: str) -> str:
    if name in _NON_UPNP_EVENT_FIELDS:
        return name
    return "".join(
        _UPNP_ALIAS_WORDS.get(part, part.capitalize()) for part in name.split("_")
    )


def number_or_none(value: object) -> object:
    if not isinstance(value, str):
        return value
    return int(value) if value.lstrip("-").isdigit() else None


def flag_or_none(value: object) -> object:
    if not isinstance(value, str):
        return value
    return {"1": True, "true": True, "0": False, "false": False}.get(value.casefold())


def split_csv(value: object) -> object:
    if not isinstance(value, str):
        return value
    return tuple(part.strip() for part in value.split(",") if part.strip())


def known_member_or_none[E: StrEnum](enum: type[E]) -> BeforeValidator:
    def coerce(value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            return enum(value)
        except ValueError:
            return None

    return BeforeValidator(coerce)
