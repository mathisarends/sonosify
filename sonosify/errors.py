from __future__ import annotations

from collections.abc import Sequence
from typing import override

from pydantic import BaseModel, ConfigDict


class ErrorDetails(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    sonos_code: str | None = None
    upnp_code: str | None = None
    description: str | None = None
    query: str | None = None
    matches: tuple[str, ...] | None = None
    services: tuple[str, ...] | None = None


class SonosifyError(Exception):
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="sonosify_error")


class InvalidArgumentError(SonosifyError, ValueError):
    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="invalid_argument")


class LifecycleError(SonosifyError):
    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="lifecycle_error")


class UnsupportedFeatureError(SonosifyError):
    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="unsupported_feature")


class DiscoveryError(SonosifyError):
    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="discovery_error")


class NetworkError(SonosifyError):
    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="network_error")


class LocalAPIError(SonosifyError):
    def __init__(
        self, message: str, *, response: dict[str, object] | None = None
    ) -> None:
        self._response = {} if response is None else response
        super().__init__(message)

    @classmethod
    def from_response(
        cls, header: dict[str, object], body: dict[str, object]
    ) -> LocalAPIError:
        response = {**header, **body}
        error_code = str(response.get("errorCode", ""))
        message = "local Sonos command failed"
        if error_code:
            message = f"{message}: {error_code}"
        return cls(message, response=response)

    @property
    def response(self) -> dict[str, object]:
        return dict(self._response)

    @override
    def error_details(self) -> ErrorDetails:
        error_code = self._response.get("errorCode")
        return ErrorDetails(
            code="local_api_error", sonos_code=str(error_code) if error_code else None
        )


class SpeakerNotFoundError(SonosifyError):
    def __init__(self, message: str, *, query: str | None = None) -> None:
        self._query = query
        super().__init__(message)

    @property
    def query(self) -> str | None:
        return self._query

    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="speaker_not_found", query=self.query)


class AmbiguousSpeakerError(SonosifyError):
    def __init__(self, query: str, matches: Sequence[str]) -> None:
        self._query = query
        self._matches = tuple(matches)
        super().__init__(
            f"ambiguous speaker {query!r}; matches: {', '.join(self._matches)}"
        )

    @property
    def query(self) -> str:
        return self._query

    @property
    def matches(self) -> tuple[str, ...]:
        return self._matches

    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(
            code="ambiguous_speaker", query=self.query, matches=self.matches
        )


class SubscriptionError(SonosifyError):
    def __init__(self, message: str, *, services: Sequence[str] = ()) -> None:
        self._services = tuple(services)
        super().__init__(message)

    @property
    def services(self) -> tuple[str, ...]:
        return self._services

    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(code="subscription_error", services=self.services)


class UPnPError(SonosifyError):
    def __init__(self, code: str, description: str = "") -> None:
        self._code = code
        self._description = description
        message = f"upnp error {code}"
        if description:
            message = f"{message}: {description}"
        super().__init__(message)

    @property
    def code(self) -> str:
        return self._code

    @property
    def description(self) -> str:
        return self._description

    @override
    def error_details(self) -> ErrorDetails:
        return ErrorDetails(
            code="upnp_error", upnp_code=self.code, description=self.description
        )
