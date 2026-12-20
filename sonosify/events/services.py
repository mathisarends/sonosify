from enum import StrEnum

from sonosify.errors import InvalidArgumentError


class EventService(StrEnum):
    ALARM_CLOCK = "alarm_clock"
    AUDIO_IN = "audio_in"
    AV_TRANSPORT = "av_transport"
    CONTENT_DIRECTORY = "content_directory"
    DEVICE_PROPERTIES = "device_properties"
    GROUP_MANAGEMENT = "group_management"
    GROUP_RENDERING_CONTROL = "group_rendering_control"
    HT_CONTROL = "ht_control"
    MUSIC_SERVICES = "music_services"
    QUEUE = "queue"
    RENDERER_CONNECTION_MANAGER = "renderer_connection_manager"
    RENDERING_CONTROL = "rendering_control"
    SERVER_CONNECTION_MANAGER = "server_connection_manager"
    SYSTEM_PROPERTIES = "system_properties"
    VIRTUAL_LINE_IN = "virtual_line_in"
    ZONE_GROUP_TOPOLOGY = "zone_group_topology"


ALL_SERVICES = tuple(EventService)
DEFAULT_SERVICES = (EventService.AV_TRANSPORT, EventService.RENDERING_CONTROL)

_SERVICE_ALIASES = {
    "".join(character for character in service if character.isalnum()): service
    for service in ALL_SERVICES
}


def require_service(service: str | EventService) -> EventService:
    normalized = normalize_service(service)
    if normalized is None:
        raise InvalidArgumentError(f"unsupported event service: {service!r}")
    return normalized


def normalize_service(service: str | EventService) -> EventService | None:
    key = "".join(character for character in service if character.isalnum())
    return _SERVICE_ALIASES.get(key.casefold())
