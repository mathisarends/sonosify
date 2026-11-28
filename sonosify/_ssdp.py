import select
import socket
import time

from ._parsing import _parse_headers

_SSDP_ADDRESS = ("239.255.255.250", 1900)
_SONOS_ST = "urn:schemas-upnp-org:device:ZonePlayer:1"
_SSDP_SEARCH_MESSAGE = "\r\n".join(
    [
        "M-SEARCH * HTTP/1.1",
        f"HOST: {_SSDP_ADDRESS[0]}:{_SSDP_ADDRESS[1]}",
        'MAN: "ssdp:discover"',
        "MX: 1",
        f"ST: {_SONOS_ST}",
        "",
        "",
    ]
).encode()


def _find_player_locations(timeout_seconds: float) -> set[str]:
    # Windows commonly prefers a virtual adapter for multicast. Send from every
    # local IPv4 address and use one deadline so extra adapters add no latency.
    locations: set[str] = set()
    sockets: list[socket.socket] = []
    try:
        for address in _local_ipv4_addresses() or ("0.0.0.0",):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            try:
                sock.bind((address, 0))
                if address != "0.0.0.0":
                    sock.setsockopt(
                        socket.IPPROTO_IP,
                        socket.IP_MULTICAST_IF,
                        socket.inet_aton(address),
                    )
                sock.setblocking(False)
                sock.sendto(_SSDP_SEARCH_MESSAGE, _SSDP_ADDRESS)
            except OSError:
                sock.close()
                continue
            sockets.append(sock)

        deadline = time.monotonic() + timeout_seconds
        while sockets and (remaining := deadline - time.monotonic()) > 0:
            readable, _, _ = select.select(sockets, [], [], remaining)
            if not readable:
                break
            for sock in readable:
                try:
                    data, _ = sock.recvfrom(65535)
                except BlockingIOError:
                    continue
                _, headers = _parse_headers(data.decode(errors="ignore"))
                location = headers.get("location")
                if location:
                    locations.add(location)
    finally:
        for sock in sockets:
            sock.close()
    return locations


def _local_ipv4_addresses() -> tuple[str, ...]:
    try:
        candidates = socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET, socket.SOCK_DGRAM
        )
    except OSError:
        return ()
    return tuple(
        dict.fromkeys(
            address[0] for *_, address in candidates if address[0] != "127.0.0.1"
        )
    )
