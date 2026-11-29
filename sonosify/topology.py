from warnings import deprecated

import httpx2

from .client import DEFAULT_TIMEOUT_SECONDS, SpeakerClient
from .errors import AmbiguousSpeakerError, SpeakerNotFoundError
from .models import Group, SpeakerInfo


class SonosSystem:
    def __init__(
        self,
        speakers: tuple[SpeakerInfo, ...],
        groups: tuple[Group, ...],
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self._speakers = speakers
        self._groups = groups
        self._timeout_seconds = timeout_seconds

    @property
    def speakers(self) -> tuple[SpeakerInfo, ...]:
        return self._speakers

    @property
    def groups(self) -> tuple[Group, ...]:
        return self._groups

    @property
    def timeout_seconds(self) -> float:
        return self._timeout_seconds

    def find(
        self,
        query: str | None = None,
        *,
        ip: str | None = None,
        include_invisible: bool = False,
    ) -> SpeakerInfo:
        candidates = (
            self._speakers
            if include_invisible
            else tuple(s for s in self._speakers if not s.invisible)
        )
        if ip is not None:
            for speaker in candidates:
                if speaker.ip == ip:
                    return speaker
            raise SpeakerNotFoundError(f"no speaker with IP {ip}", query=ip)

        if not query:
            visible = [speaker for speaker in candidates if speaker.room_name]
            if len(visible) == 1:
                return visible[0]
            raise SpeakerNotFoundError(
                "room name is required when multiple speakers are available"
            )

        normalized = query.casefold()
        exact = [
            speaker
            for speaker in candidates
            if speaker.room_name.casefold() == normalized
        ]
        if len(exact) == 1:
            return exact[0]

        fuzzy = [
            speaker
            for speaker in candidates
            if normalized in speaker.room_name.casefold()
        ]
        if len(fuzzy) == 1:
            return fuzzy[0]
        if len(fuzzy) > 1:
            room_names = [speaker.room_name for speaker in fuzzy]
            raise AmbiguousSpeakerError(query, room_names)
        raise SpeakerNotFoundError(f"no speaker matching {query!r}", query=query)

    def coordinator_for(self, speaker: SpeakerInfo) -> SpeakerInfo:
        uid = speaker.coordinator_uid or speaker.uid
        if not uid:
            return speaker
        for candidate in self._speakers:
            if candidate.uid == uid:
                return candidate
        return speaker

    @deprecated(
        "SonosSystem.client() is deprecated. Use SonosController.speaker() for "
        "room control, or SpeakerClient.from_speaker() for a specific device."
    )
    def client(
        self,
        query: str | None = None,
        *,
        ip: str | None = None,
        coordinator: bool = True,
        include_invisible: bool = False,
        http_client: httpx2.AsyncClient | None = None,
    ) -> SpeakerClient:
        speaker = self.find(query, ip=ip, include_invisible=include_invisible)
        if coordinator:
            speaker = self.coordinator_for(speaker)
        return SpeakerClient.from_speaker(
            speaker, timeout_seconds=self._timeout_seconds, http_client=http_client
        )
