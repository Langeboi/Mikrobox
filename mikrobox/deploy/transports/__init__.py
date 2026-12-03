"""Byte streams to a device's console, one per transport."""

from __future__ import annotations

from ..config import DeploySettings
from ..models import Credentials, Target, Transport


def open_stream(target: Target, creds: Credentials, settings: DeploySettings,
                login_suffix: str = "", term: str = "dumb"):
    """Connect and return (stream, needs_username). needs_username is False when the
    transport has already authenticated (SSH, MAC-Telnet). login_suffix is appended to the
    username (RouterOS console options); leave it empty for an interactive session."""
    if target.transport == Transport.serial:
        from .serial import SerialStream

        return SerialStream(target.serial_port, target.baud), True
    if target.transport == Transport.mac:
        from .mactelnet import MacTelnetStream

        return MacTelnetStream(settings.mactelnet_binary, target.mac, creds, login_suffix), False
    from .ssh import SSHStream

    return SSHStream(target.host, target.port, creds, login_suffix, term), False
