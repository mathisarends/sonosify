import socket as _socket

from .errors import NetworkError as _NetworkError


def _local_ip_for(remote_ip: str) -> str:
    # Connecting a datagram socket sends nothing; it only selects the route.
    try:
        with _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM) as sock:
            sock.connect((remote_ip, 1400))
            return str(sock.getsockname()[0])
    except OSError as exc:
        raise _NetworkError(f"no local address reaches {remote_ip}: {exc}") from exc
