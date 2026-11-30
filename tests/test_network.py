import ipaddress

import pytest

from sonosify import NetworkError
from sonosify.network import (
    _local_ip_for,  # smelt: ignore[TST002] -- shared networking primitive
)


def test_local_ip_for_returns_the_address_of_the_outgoing_interface() -> None:
    assert ipaddress.ip_address(_local_ip_for("127.0.0.1")).is_loopback


def test_local_ip_for_reports_an_unreachable_player() -> None:
    with pytest.raises(NetworkError, match="no local address reaches"):
        _local_ip_for("256.0.0.1")
