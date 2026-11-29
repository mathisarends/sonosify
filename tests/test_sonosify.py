import pytest

import sonosify
import sonosify.clip
import sonosify.errors
import sonosify.events
import sonosify.models


@pytest.mark.parametrize(
    "module",
    [sonosify.clip, sonosify.errors, sonosify.models],
    ids=lambda m: m.__name__,
)
def test_every_public_class_is_importable_from_the_package(module: object) -> None:
    public = {
        name: value
        for name, value in vars(module).items()
        if isinstance(value, type)
        and not name.startswith("_")
        and value.__module__.startswith("sonosify")
    }

    assert public
    assert {name: getattr(sonosify, name, None) for name in public} == public


def test_legacy_speaker_names_remain_importable() -> None:
    assert sonosify.SonosClient is sonosify.SpeakerClient
    assert sonosify.Speaker is sonosify.SpeakerInfo


def test_events_package_exports_no_names_of_other_packages() -> None:
    assert not hasattr(sonosify.events, "PlayMode")
    assert not hasattr(sonosify.events, "TransportState")
