"""Find MikroTik devices on the local segment with MNDP (UDP 5678), like Winbox's Neighbors tab."""

from __future__ import annotations

import socket
import struct
import time
from dataclasses import asdict, dataclass

MNDP_PORT = 5678

T_MAC, T_IDENTITY, T_VERSION, T_PLATFORM, T_UPTIME = 1, 5, 7, 8, 10
T_SOFTWARE_ID, T_BOARD, T_IPV6, T_INTERFACE, T_IPV4 = 11, 12, 15, 16, 17


@dataclass
class Neighbor:
    mac: str
    identity: str = ""
    version: str = ""
    platform: str = ""
    board: str = ""
    ipv4: str = ""
    interface: str = ""
    uptime: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


def parse(packet: bytes) -> Neighbor | None:
    if len(packet) < 4:
        return None
    pos = 4  # 2 bytes header, 2 bytes sequence
    fields: dict[int, bytes] = {}
    while pos + 4 <= len(packet):
        t, n = struct.unpack_from(">HH", packet, pos)
        pos += 4
        fields[t] = packet[pos : pos + n]
        pos += n
    mac = fields.get(T_MAC)
    if not mac or len(mac) != 6:
        return None

    def s(t: int) -> str:
        return fields.get(t, b"").decode("utf-8", "replace")

    ipv4 = fields.get(T_IPV4, b"")
    uptime = fields.get(T_UPTIME, b"")
    return Neighbor(
        mac=":".join(f"{b:02X}" for b in mac),
        identity=s(T_IDENTITY),
        version=s(T_VERSION),
        platform=s(T_PLATFORM),
        board=s(T_BOARD),
        ipv4=socket.inet_ntoa(ipv4) if len(ipv4) == 4 else "",
        interface=s(T_INTERFACE),
        uptime=struct.unpack("<I", uptime)[0] if len(uptime) == 4 else 0,
    )


def discover(seconds: float = 5.0) -> list[Neighbor]:
    """Ask for announcements and collect replies. Devices also announce every 60 s on their own."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    found: dict[str, Neighbor] = {}
    try:
        sock.bind(("", MNDP_PORT))
        end = time.monotonic() + seconds
        next_ask = 0.0
        while (left := end - time.monotonic()) > 0:
            if time.monotonic() >= next_ask:
                try:
                    sock.sendto(b"\x00\x00\x00\x00", ("255.255.255.255", MNDP_PORT))
                except OSError:
                    pass
                next_ask = time.monotonic() + 1.5
            sock.settimeout(min(left, 0.5))
            try:
                data, _ = sock.recvfrom(2048)
            except (TimeoutError, socket.timeout):
                continue
            n = parse(data)
            if n:
                found[n.mac] = n
    finally:
        sock.close()
    return sorted(found.values(), key=lambda n: n.mac)
