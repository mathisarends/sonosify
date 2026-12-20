import pytest

from sonosify import EventService, InvalidArgumentError
from sonosify.events.services import normalize_service, require_service


def test_normalize_service_accepts_punctuation_and_camel_case() -> None:
    assert normalize_service("AVTransport") is EventService.AV_TRANSPORT
    assert normalize_service("av_transport") is EventService.AV_TRANSPORT
    assert normalize_service("rendering-control") is EventService.RENDERING_CONTROL
    assert normalize_service(EventService.QUEUE) is EventService.QUEUE


def test_normalize_service_returns_none_for_unknown_service() -> None:
    assert normalize_service("nonexistent") is None


def test_require_service_rejects_unknown_service() -> None:
    with pytest.raises(InvalidArgumentError, match="unsupported event service"):
        require_service("nonexistent")
