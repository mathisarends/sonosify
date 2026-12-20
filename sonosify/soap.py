import logging
from collections.abc import Mapping
from html import escape
from xml.etree import ElementTree

import httpx2

from .errors import LocalAPIError, NetworkError, UPnPError
from .parsing import find_element, local_name

logger = logging.getLogger(__name__)

_SOAP_ENV_NS = "http://schemas.xmlsoap.org/soap/envelope/"


async def soap_call(
    client: httpx2.AsyncClient,
    endpoint_url: str,
    service_urn: str,
    *,
    action: str,
    args: Mapping[str, object] | None = None,
) -> dict[str, str]:
    envelope = _build_envelope(service_urn, action, args)
    logger.debug("-> POST %s %s#%s\n%s", endpoint_url, service_urn, action, envelope)
    try:
        response = await client.post(
            endpoint_url,
            content=envelope,
            headers={
                "Content-Type": 'text/xml; charset="utf-8"',
                "SOAPACTION": f'"{service_urn}#{action}"',
            },
        )
    except httpx2.TimeoutException as exc:
        raise NetworkError(f"request to {endpoint_url} timed out") from exc
    except httpx2.RequestError as exc:
        raise NetworkError(f"request to {endpoint_url} failed: {exc}") from exc
    logger.debug(
        "<- %s %s#%s\n%s", response.status_code, service_urn, action, response.text
    )
    if response.status_code == httpx2.codes.OK:
        return _parse_response(response.content)

    if response.status_code == httpx2.codes.INTERNAL_SERVER_ERROR:
        error = _parse_upnp_error(response.content)
        if error is not None:
            raise error

    try:
        response.raise_for_status()
    except httpx2.HTTPStatusError as exc:
        raise NetworkError(f"request to {endpoint_url} failed: {exc}") from exc
    return {}


def _build_envelope(
    service_urn: str, action: str, args: Mapping[str, object] | None = None
) -> str:
    body = [
        '<?xml version="1.0"?>',
        f'<s:Envelope xmlns:s="{_SOAP_ENV_NS}" s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">',
        "<s:Body>",
        f'<u:{action} xmlns:u="{escape(service_urn, quote=True)}">',
    ]
    for key, value in sorted(({} if args is None else args).items()):
        safe_key = _safe_tag(key)
        body.append(f"<{safe_key}>{escape(str(value), quote=False)}</{safe_key}>")
    body.extend([f"</u:{action}>", "</s:Body>", "</s:Envelope>"])
    return "".join(body)


def _parse_response(raw: str | bytes) -> dict[str, str]:
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError as exc:
        raise LocalAPIError("player returned an invalid SOAP response") from exc
    body = find_element(root, "Body")
    if body is None or not list(body):
        return {}

    response = list(body)[0]
    return {
        local_name(child.tag): "".join(child.itertext()) for child in list(response)
    }


def _parse_upnp_error(raw: str | bytes) -> UPnPError | None:
    try:
        root = ElementTree.fromstring(raw)
    except ElementTree.ParseError:
        return None

    upnp = find_element(root, "UPnPError")
    if upnp is None:
        return None

    code = ""
    description = ""
    for child in list(upnp):
        name = local_name(child.tag)
        if name == "errorCode":
            code = (child.text or "").strip()
        elif name == "errorDescription":
            description = (child.text or "").strip()
    if not code and not description:
        return None
    return UPnPError(code=code, description=description)


def _safe_tag(tag: str) -> str:
    return "".join(char for char in tag if char.isalnum() or char in "_-")
