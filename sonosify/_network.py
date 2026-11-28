import socket as _socket


def _local_ip_for(remote_ip: str) -> str:
    # Connecting a datagram socket sends nothing; it only selects the route.
    with _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM) as sock:
        sock.connect((remote_ip, 1400))
        return str(sock.getsockname()[0])
