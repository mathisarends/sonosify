import ipaddress

from sonosify._network import (
    _local_ip_for,  # smelt: ignore[TST002] -- shared networking primitive
)


def test_local_ip_for_returns_the_address_of_the_outgoing_interface() -> None:
    assert ipaddress.ip_address(_local_ip_for("127.0.0.1")).is_loopback
