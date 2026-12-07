"""Magic Packet bauen und per UDP-Broadcast senden."""

from __future__ import annotations

import re
import socket
import time
from collections.abc import Callable

_HEX12 = re.compile(r"[0-9a-f]{12}")


def normalize_mac(value: str) -> str:
    """Gibt die MAC als ``aa:bb:cc:dd:ee:ff`` zurück.

    Akzeptiert ``:`` und ``-`` als Trenner (auch gemischt), 12 Hex-Zeichen ohne
    Trenner sowie führende/abschließende Leerzeichen. Alles andere -> ValueError.
    """
    raw = (value or "").strip().lower()
    digits = raw.replace(":", "").replace("-", "")
    if not _HEX12.fullmatch(digits):
        raise ValueError(f"Ungültige MAC-Adresse: {value!r}")
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def build_magic_packet(mac: str) -> bytes:
    """6 x 0xFF gefolgt von 16 x MAC = 102 Bytes."""
    mac_bytes = bytes.fromhex(normalize_mac(mac).replace(":", ""))
    return b"\xff" * 6 + mac_bytes * 16


def _udp_socket() -> socket.socket:
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


def send_magic_packet(
    mac: str,
    broadcast_addr: str,
    *,
    ports: tuple[int, ...] = (9, 7),
    repeat: int = 3,
    interval: float = 0.2,
    sock_factory: Callable[[], socket.socket] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Sendet das Magic Packet ``repeat``-mal an jeden Port; gibt die Anzahl gesendeter Pakete zurück."""
    packet = build_magic_packet(mac)
    sock = (sock_factory or _udp_socket)()
    sent = 0
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for attempt in range(repeat):
            if attempt:
                sleep(interval)
            for port in ports:
                sock.sendto(packet, (broadcast_addr, port))
                sent += 1
    finally:
        sock.close()
    return sent
