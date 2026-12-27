from enum import StrEnum

from pydantic import AliasGenerator, BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel


class ClipPriority(StrEnum):
    LOW = "LOW"
    HIGH = "HIGH"


class ClipType(StrEnum):
    CHIME = "CHIME"
    CUSTOM = "CUSTOM"
    VOICE_ASSISTANT = "VOICE_ASSISTANT"


class ClipLEDBehavior(StrEnum):
    NONE = "NONE"
    WHITE_LED_QUICK_BREATHING = "WHITE_LED_QUICK_BREATHING"


class ClipStatus(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"
    DONE = "DONE"
    DISMISSED = "DISMISSED"
    ERROR = "ERROR"
    INTERRUPTED = "INTERRUPTED"


_TERMINAL_CLIP_STATES = {
    ClipStatus.DISMISSED,
    ClipStatus.DONE,
    ClipStatus.ERROR,
    ClipStatus.INTERRUPTED,
}


class ClipContentType(StrEnum):
    MPEG = "audio/mpeg"
    WAV = "audio/wav"


class AudioClipOptions(BaseModel):
    """How a clip plays, independent of where its audio comes from.

    Serializes to the option names of the ``loadAudioClip`` command.
    """

    model_config = ConfigDict(
        alias_generator=AliasGenerator(serialization_alias=to_camel),
        extra="forbid",
        frozen=True,
    )

    app_id: str = Field(min_length=1, max_length=127)
    name: str = Field("sonosify", min_length=1, max_length=64)
    volume: int | None = Field(None, ge=0, le=100)
    priority: ClipPriority = ClipPriority.LOW
    clip_type: ClipType | None = None
    led_behavior: ClipLEDBehavior = Field(
        ClipLEDBehavior.NONE, serialization_alias="clipLEDBehavior"
    )


class AudioClipTiming(BaseModel):
    """Local time.monotonic() seconds at the first observation of each milestone.

    A missing observation stays None. ACTIVE is a player report, so its receipt
    time can differ from the instant sound reaches a microphone.
    """

    model_config = ConfigDict(frozen=True)

    requested_at: float | None = None
    active_at: float | None = None
    finished_at: float | None = None


class AudioClip(BaseModel):
    """Typed view of the ``loadAudioClip`` WebSocket command response."""

    model_config = ConfigDict(
        alias_generator=to_camel,
        extra="allow",
        frozen=True,
        populate_by_name=True,
    )

    id: str
    name: str
    app_id: str
    priority: ClipPriority = ClipPriority.LOW
    clip_type: ClipType | None = None
    status: ClipStatus | None = None
    error_code: str = ""


def has_finished(clip: AudioClip) -> bool:
    return clip.status in _TERMINAL_CLIP_STATES
