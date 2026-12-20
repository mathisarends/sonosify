from html import escape
from xml.etree import ElementTree

from .errors import LocalAPIError
from .models import Favorite, Track
from .parsing import element_text, find_element, local_name

_DIDL_NS = "urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_UPNP_NS = "urn:schemas-upnp-org:metadata-1-0/upnp/"
_RINCON_NS = "urn:schemas-rinconnetworks-com:metadata-1-0/"


def parse_track_metadata(
    metadata: str, *, uri: str = "", duration: str = "", position: int | None = None
) -> Track:
    if not metadata:
        return Track(uri=uri, duration=duration, position=position)

    try:
        root = ElementTree.fromstring(metadata)
    except ElementTree.ParseError:
        return Track(uri=uri, duration=duration, position=position)

    item = find_element(root, "item")
    if item is None:
        item = root
    return _track(item, uri=uri, duration=duration, position=position)


def parse_device_uid(description: bytes) -> str:
    try:
        root = ElementTree.fromstring(description)
    except ElementTree.ParseError as exc:
        raise LocalAPIError("player returned invalid device metadata") from exc
    for element in root.iter():
        if local_name(element.tag) == "UDN" and element.text:
            uid = element.text.strip().removeprefix("uuid:")
            if uid:
                return uid
    raise LocalAPIError("player device metadata contains no UDN")


def parse_queue(metadata: str, *, first_position: int) -> list[Track]:
    if not metadata:
        return []

    try:
        root = ElementTree.fromstring(metadata)
    except ElementTree.ParseError:
        return []

    items = (item for item in root.iter() if local_name(item.tag) == "item")
    tracks = []
    for position, item in enumerate(items, start=first_position):
        resource = find_element(item, "res")
        duration = "" if resource is None else resource.get("duration", "")
        tracks.append(_track(item, uri="", duration=duration, position=position))
    return tracks


def parse_favorites(metadata: str) -> list[Favorite]:
    if not metadata:
        return []

    try:
        root = ElementTree.fromstring(metadata)
    except ElementTree.ParseError:
        return []

    favorites: list[Favorite] = []
    for item in root.iter():
        if local_name(item.tag) not in {"item", "container"}:
            continue
        favorites.append(
            Favorite(
                title=element_text(item, "title"),
                uri=element_text(item, "res"),
                metadata=element_text(item, "resMD")
                or ElementTree.tostring(item, encoding="unicode"),
                album_art_uri=element_text(item, "albumArtURI"),
            )
        )
    return favorites


def radio_uri(uri: str) -> str:
    if uri.startswith(("http://", "https://")):
        return f"x-rincon-mp3radio://{uri.split('://', 1)[1]}"
    return uri


def radio_metadata(title: str, uri: str) -> str:
    safe_title = escape(title, quote=False)
    safe_uri = escape(uri, quote=False)
    return (
        f'<DIDL-Lite xmlns:dc="{_DC_NS}" xmlns:upnp="{_UPNP_NS}" '
        f'xmlns:r="{_RINCON_NS}" xmlns="{_DIDL_NS}">'
        '<item id="R:0/0/0" parentID="R:0/0" restricted="true">'
        f"<dc:title>{safe_title}</dc:title>"
        "<upnp:class>object.item.audioItem.audioBroadcast</upnp:class>"
        f'<res protocolInfo="x-rincon-mp3radio:*:*:*">{safe_uri}</res>'
        "</item>"
        "</DIDL-Lite>"
    )


def _track(
    item: ElementTree.Element, *, uri: str, duration: str, position: int | None
) -> Track:
    return Track(
        title=element_text(item, "title"),
        creator=element_text(item, "creator"),
        album=element_text(item, "album"),
        uri=uri or element_text(item, "res"),
        album_art_uri=element_text(item, "albumArtURI"),
        duration=duration,
        position=position,
    )
