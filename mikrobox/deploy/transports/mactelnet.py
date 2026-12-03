"""Log in by MAC address with MikroTik's MAC-Telnet protocol (UDP 20561, layer 2 only).

This is the same access Winbox uses for "connect to MAC": the device needs no IP address,
only a cable on the same segment. We run the open-source `mactelnet` client in a pty;
recent versions support RouterOS 7's EC-SRP login. It needs root for raw sockets.
"""

from __future__ import annotations

import os
import pty
import select
import signal
import subprocess

from ..models import Credentials


class MacTelnetStream:
    def __init__(self, binary: str, mac: str, creds: Credentials, login_suffix: str = "") -> None:
        master, slave = pty.openpty()
        cmd = [binary, "-A", "-u", creds.username + login_suffix, "-p", creds.password, mac]
        self.proc = subprocess.Popen(
            cmd, stdin=slave, stdout=slave, stderr=slave, close_fds=True, start_new_session=True
        )
        os.close(slave)
        self.fd = master

    def read(self, timeout: float) -> bytes:
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            if self.proc.poll() is not None:
                raise EOFError(f"mactelnet exited with code {self.proc.returncode}")
            return b""
        try:
            data = os.read(self.fd, 4096)
        except OSError:
            data = b""
        if not data:
            raise EOFError("mactelnet session closed")
        return data

    def write(self, data: bytes) -> None:
        os.write(self.fd, data)

    def resize(self, cols: int, rows: int) -> None:
        import fcntl
        import struct
        import termios
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        os.close(self.fd)
