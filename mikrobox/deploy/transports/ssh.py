"""SSH: an interactive shell for the console logic, plus SFTP for uploading scripts."""

from __future__ import annotations

import io

import paramiko

from ..models import Credentials


class SSHStream:
    def __init__(self, host: str, port: int, creds: Credentials, login_suffix: str = "",
                 term: str = "dumb") -> None:
        self.client = paramiko.SSHClient()
        # Factory-fresh and freshly reset devices get new host keys, so pinning is not useful here.
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.client.connect(
            host,
            port=port,
            username=creds.username + login_suffix,
            password=creds.password or None,
            key_filename=creds.key_file or None,
            look_for_keys=False,
            allow_agent=False,
            timeout=15,
            banner_timeout=15,
            auth_timeout=15,
        )
        self.chan = self.client.invoke_shell(term=term, width=512 if term == "dumb" else 120,
                                             height=200 if term == "dumb" else 32)

    def read(self, timeout: float) -> bytes:
        self.chan.settimeout(timeout)
        try:
            data = self.chan.recv(4096)
        except TimeoutError:
            return b""
        except OSError:  # socket.timeout on older Pythons
            if self.chan.closed:
                raise EOFError("ssh session closed")
            return b""
        if not data:
            raise EOFError("ssh session closed")
        return data

    def write(self, data: bytes) -> None:
        self.chan.sendall(data)

    def resize(self, cols: int, rows: int) -> None:
        self.chan.resize_pty(width=cols, height=rows)

    def upload(self, name: str, text: str) -> None:
        sftp = self.client.open_sftp()
        try:
            sftp.putfo(io.BytesIO(text.encode()), name)
        finally:
            sftp.close()

    def close(self) -> None:
        self.client.close()
