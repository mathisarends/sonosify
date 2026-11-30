import select
import socket
from collections.abc import Callable, Sequence

import pytest

from sonosify.ssdp import (
    _find_player_locations,  # smelt: ignore[TST002] -- the socket boundary below discover()
)

_SPEAKER_REPLY = b"HTTP/1.1 200 OK\r\nLOCATION: http://speaker/device.xml\r\n\r\n"
_REPLY_WITHOUT_LOCATION = b"HTTP/1.1 200 OK\r\n\r\n"


class _Socket:
    def __init__(self, replies: dict[str, bytes], unbindable: Sequence[str]) -> None:
        self._replies = replies
        self._unbindable = unbindable
        self.address = ""
        self.sent: list[tuple[bytes, tuple[str, int]]] = []
        self.closed = False

    def bind(self, address: tuple[str, int]) -> None:
        self.address, _ = address
        if self.address in self._unbindable:
            raise OSError("address not available")

    def setsockopt(self, *args: object) -> None:
        pass

    def setblocking(self, value: bool) -> None:
        assert value is False

    def sendto(self, message: bytes, address: tuple[str, int]) -> None:
        self.sent.append((message, address))

    def recvfrom(self, size: int) -> tuple[bytes, tuple[str, int]]:
        if self.address not in self._replies:
            raise BlockingIOError
        return self._replies[self.address], (self.address, 1900)

    def close(self) -> None:
        self.closed = True


type _InstallSockets = Callable[..., list[_Socket]]


@pytest.fixture
def install_sockets(monkeypatch: pytest.MonkeyPatch) -> _InstallSockets:
    def install(
        *,
        addresses: Sequence[str] | Exception,
        replies: dict[str, bytes],
        unbindable: Sequence[str] = (),
    ) -> list[_Socket]:
        sockets: list[_Socket] = []
        polls = 0

        def getaddrinfo(*args: object) -> list[tuple[object, ...]]:
            if isinstance(addresses, Exception):
                raise addresses
            return [(None, None, None, "", (address, 0)) for address in addresses]

        def create(*args: object) -> _Socket:
            sockets.append(_Socket(replies, unbindable))
            return sockets[-1]

        def poll(
            readable: list[_Socket], *args: object
        ) -> tuple[list[_Socket], list[_Socket], list[_Socket]]:
            nonlocal polls
            polls += 1
            return (readable if polls == 1 else []), [], []

        monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
        monkeypatch.setattr(socket, "socket", create)
        monkeypatch.setattr(select, "select", poll)
        return sockets

    return install


def test_searches_every_local_interface_once(install_sockets: _InstallSockets) -> None:
    sockets = install_sockets(
        addresses=["192.168.1.10", "192.168.56.1", "192.168.1.10", "127.0.0.1"],
        replies={
            "192.168.1.10": _SPEAKER_REPLY,
            "192.168.56.1": _REPLY_WITHOUT_LOCATION,
        },
    )

    locations = _find_player_locations(0.1)

    assert locations == {"http://speaker/device.xml"}
    assert [sock.address for sock in sockets] == [
        "192.168.1.10",
        "192.168.56.1",
        "0.0.0.0",
    ]
    assert all(sock.closed for sock in sockets)


def test_searches_for_zone_players_on_the_ssdp_group(
    install_sockets: _InstallSockets,
) -> None:
    sockets = install_sockets(addresses=["192.168.1.10"], replies={})

    _find_player_locations(0.1)

    ((message, address),) = sockets[0].sent
    assert address == ("239.255.255.250", 1900)
    assert message.startswith(b"M-SEARCH * HTTP/1.1\r\n")
    assert b"\r\nST: urn:schemas-upnp-org:device:ZonePlayer:1\r\n" in message


def test_skips_interfaces_that_cannot_be_bound(
    install_sockets: _InstallSockets,
) -> None:
    sockets = install_sockets(
        addresses=["192.168.1.10", "192.168.56.1"],
        replies={"192.168.56.1": _SPEAKER_REPLY},
        unbindable=["192.168.1.10"],
    )

    locations = _find_player_locations(0.1)

    assert locations == {"http://speaker/device.xml"}
    assert [sock.closed for sock in sockets] == [True, True, True]


def test_ignores_sockets_that_have_nothing_to_read(
    install_sockets: _InstallSockets,
) -> None:
    sockets = install_sockets(addresses=["192.168.1.10"], replies={})

    assert _find_player_locations(0.1) == set()
    assert sockets[0].closed


def test_searches_the_default_interface_if_the_lookup_fails(
    install_sockets: _InstallSockets,
) -> None:
    sockets = install_sockets(
        addresses=OSError("no dns available"), replies={"0.0.0.0": _SPEAKER_REPLY}
    )

    locations = _find_player_locations(0.1)

    assert locations == {"http://speaker/device.xml"}
    assert [sock.address for sock in sockets] == ["0.0.0.0"]


@pytest.mark.parametrize("loopback", ["127.0.0.1", "127.0.1.1"])
def test_searches_the_default_interface_if_the_hostname_is_a_loopback(
    install_sockets: _InstallSockets, loopback: str
) -> None:
    sockets = install_sockets(addresses=[loopback], replies={"0.0.0.0": _SPEAKER_REPLY})

    locations = _find_player_locations(0.1)

    assert locations == {"http://speaker/device.xml"}
    assert [sock.address for sock in sockets] == ["0.0.0.0"]
