import pytest

from sonosify import ALL_SERVICES, EventService, UnknownSonosEvent
from sonosify.events.registry import event_path, event_type


def test_event_type_falls_back_to_unknown_event() -> None:
    assert event_type("nonexistent") is UnknownSonosEvent
    assert event_type("ZoneGroupTopology").event_path == "/ZoneGroupTopology/Event"


@pytest.mark.parametrize("service", ALL_SERVICES)
def test_every_service_maps_to_a_distinct_typed_event(service: EventService) -> None:
    model = event_type(service)

    assert model is not UnknownSonosEvent
    assert model().service is service
    assert event_path(service).endswith("/Event")


def test_all_services_have_unique_event_paths() -> None:
    paths = [event_path(service) for service in ALL_SERVICES]

    assert len(set(paths)) == len(paths)
