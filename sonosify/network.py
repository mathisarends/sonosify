import socket

from .errors import NetworkError


def local_ip_for(remote_ip: str) -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route_probe:
            route_probe.connect((remote_ip, 1400))
            return str(route_probe.getsockname()[0])
    except OSError as exc:
        raise NetworkError(f"no local address reaches {remote_ip}: {exc}") from exc
