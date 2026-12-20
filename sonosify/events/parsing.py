from xml.etree import ElementTree

from sonosify.parsing import local_name

from .models import RawEventValues, SonosEvent
from .registry import event_type
from .services import normalize_service

_LAST_CHANGE_CONTAINERS = frozenset({"Event", "InstanceID", "QueueID"})
_MASTER_CHANNEL = "Master"


def parse_notify_event(
    raw: str | bytes, *, service: str, sid: str = "", sequence: int | None = None
) -> SonosEvent:
    values = _property_values(raw)
    normalized = normalize_service(service)
    return event_type(service).model_validate(
        {
            **values,
            "service": normalized or service,
            "values": values,
            "sequence": sequence,
            "sid": sid,
        }
    )


def _property_values(raw: str | bytes) -> RawEventValues:
    values: RawEventValues = {}
    for property_element in ElementTree.fromstring(raw).iter():
        if local_name(property_element.tag) != "property":
            continue
        for child in property_element:
            name = local_name(child.tag)
            text = child.text or ""
            if name == "LastChange":
                values.update(_parse_last_change(text))
            else:
                values[name] = text
    return values


def _parse_last_change(raw: str) -> RawEventValues:
    if not raw:
        return {}
    values: RawEventValues = {}
    for element in ElementTree.fromstring(raw).iter():
        name = local_name(element.tag)
        value = element.attrib.get("val")
        if value is None or name in _LAST_CHANGE_CONTAINERS:
            continue
        channel = element.attrib.get("channel", _MASTER_CHANNEL)
        values[name if channel == _MASTER_CHANNEL else f"{name}:{channel}"] = value
    return values
