from html import escape
from xml.etree import ElementTree

from .models import Favorite, Track
from .parsing import _element_text, _find_element, _local_name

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

    item = _find_element(root, "item")
    if item is None:
        item = root
    return _track(item, uri=uri, duration=duration, position=position)


def parse_queue(metadata: str, *, first_position: int) -> list[Track]:
    if not metadata:
        return []

    try:
        root = ElementTree.fromstring(metadata)
    except ElementTree.ParseError:
        return []

    items = (item for item in root.iter() if _local_name(item.tag) == "item")
    tracks = []
    for position, item in enumerate(items, start=first_position):
        resource = _find_element(item, "res")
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
        if _local_name(item.tag) not in {"item", "container"}:
            continue
        favorites.append(
            Favorite(
                title=_element_text(item, "title"),
                uri=_element_text(item, "res"),
                # The item describes the favorites list entry; the metadata the
                # player needs to start the favorite is embedded in it.
                metadata=_element_text(item, "resMD")
                or ElementTree.tostring(item, encoding="unicode"),
                album_art_uri=_element_text(item, "albumArtURI"),
            )
        )
    return favorites


def radio_uri(uri: str) -> str:
    """Rewrite a plain http(s) stream URL to the x-rincon-mp3radio scheme.

    Sonos renderers validate the res protocolInfo declared in the DIDL
    metadata against the CurrentURI's own scheme; a plain http(s) URI paired
    with x-rincon-mp3radio metadata is rejected as an illegal MIME type
    (UPnP error 714).
    """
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
        title=_element_text(item, "title"),
        creator=_element_text(item, "creator"),
        album=_element_text(item, "album"),
        uri=uri or _element_text(item, "res"),
        album_art_uri=_element_text(item, "albumArtURI"),
        duration=duration,
        position=position,
    )
