"""USB-serial console cables. Each port is opened independently, so many can run at once."""

from __future__ import annotations

import glob

import serial  # pyserial


class SerialStream:
    def __init__(self, port: str, baud: int = 115200) -> None:
        self.ser = serial.Serial(port, baud, timeout=0.5, write_timeout=10, exclusive=True)

    def read(self, timeout: float) -> bytes:
        self.ser.timeout = timeout
        first = self.ser.read(1)
        if not first:
            return b""
        return first + self.ser.read(self.ser.in_waiting)

    def write(self, data: bytes) -> None:
        self.ser.write(data)
        self.ser.flush()

    def close(self) -> None:
        self.ser.close()


def list_ports(patterns: tuple[str, ...]) -> list[str]:
    found: list[str] = []
    for pat in patterns:
        found.extend(sorted(glob.glob(pat)))
    return found
