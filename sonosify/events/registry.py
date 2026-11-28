from .models import (
    AlarmClockEvent,
    AudioInEvent,
    AVTransportEvent,
    ContentDirectoryEvent,
    DevicePropertiesEvent,
    GroupManagementEvent,
    GroupRenderingControlEvent,
    HTControlEvent,
    MusicServicesEvent,
    QueueEvent,
    RendererConnectionManagerEvent,
    RenderingControlEvent,
    ServerConnectionManagerEvent,
    SonosEvent,
    SystemPropertiesEvent,
    UnknownSonosEvent,
    VirtualLineInEvent,
    ZoneGroupTopologyEvent,
)
from .services import EventService, normalize_service, require_service

_EVENT_TYPES: dict[EventService, type[SonosEvent]] = {
    EventService.ALARM_CLOCK: AlarmClockEvent,
    EventService.AUDIO_IN: AudioInEvent,
    EventService.AV_TRANSPORT: AVTransportEvent,
    EventService.CONTENT_DIRECTORY: ContentDirectoryEvent,
    EventService.DEVICE_PROPERTIES: DevicePropertiesEvent,
    EventService.GROUP_MANAGEMENT: GroupManagementEvent,
    EventService.GROUP_RENDERING_CONTROL: GroupRenderingControlEvent,
    EventService.HT_CONTROL: HTControlEvent,
    EventService.MUSIC_SERVICES: MusicServicesEvent,
    EventService.QUEUE: QueueEvent,
    EventService.RENDERER_CONNECTION_MANAGER: RendererConnectionManagerEvent,
    EventService.RENDERING_CONTROL: RenderingControlEvent,
    EventService.SERVER_CONNECTION_MANAGER: ServerConnectionManagerEvent,
    EventService.SYSTEM_PROPERTIES: SystemPropertiesEvent,
    EventService.VIRTUAL_LINE_IN: VirtualLineInEvent,
    EventService.ZONE_GROUP_TOPOLOGY: ZoneGroupTopologyEvent,
}


def event_type(service: str | EventService) -> type[SonosEvent]:
    normalized = normalize_service(service)
    return UnknownSonosEvent if normalized is None else _EVENT_TYPES[normalized]


def event_path(service: str | EventService) -> str:
    return _EVENT_TYPES[require_service(service)].event_path
