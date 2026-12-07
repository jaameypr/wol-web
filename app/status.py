"""Online-Status des Ziel-PCs per TCP-Connect."""

from __future__ import annotations

import socket


def is_online(ip: str, port: int, timeout: float = 1.0) -> bool:
    """True, wenn ``ip:port`` innerhalb von ``timeout`` Sekunden eine TCP-Verbindung annimmt."""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except (OSError, ValueError, OverflowError):
        # OSError: abgelehnt, Timeout, unauflösbar; ValueError/OverflowError: ungültiger Host/Port.
        return False
