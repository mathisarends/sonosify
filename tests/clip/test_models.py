import pytest
from pydantic import ValidationError

from sonosify import AudioClipOptions, ClipPriority, ClipType


@pytest.mark.parametrize(
    "field",
    [
        {"name": ""},
        {"name": "x" * 65},
        {"app_id": ""},
        {"app_id": "x" * 128},
        {"volume": -1},
        {"volume": 101},
        {"unknown": "option"},
    ],
    ids=lambda field: next(iter(field)),
)
def test_options_reject_values_the_player_would_not_accept(
    field: dict[str, object],
) -> None:
    with pytest.raises(ValidationError, match=next(iter(field))):
        AudioClipOptions(**{"app_id": "com.example.agent", **field})


def test_options_accept_the_documented_limits() -> None:
    options = AudioClipOptions(app_id="x" * 127, name="x" * 64, volume=100)

    assert options.volume == 100


def test_options_serialize_to_the_names_of_the_load_command() -> None:
    options = AudioClipOptions(
        app_id="com.example.agent",
        volume=0,
        priority=ClipPriority.HIGH,
        clip_type=ClipType.CHIME,
    )

    assert options.model_dump(mode="json", by_alias=True, exclude_none=True) == {
        "appId": "com.example.agent",
        "name": "sonosify",
        "volume": 0,
        "priority": "HIGH",
        "clipType": "CHIME",
        "clipLEDBehavior": "NONE",
    }


def test_options_are_immutable_and_shareable() -> None:
    options = AudioClipOptions(app_id="com.example.agent")

    louder = options.model_copy(update={"volume": 40})

    assert options.volume is None
    assert louder.volume == 40
    with pytest.raises(ValidationError, match="frozen"):
        options.volume = 10
