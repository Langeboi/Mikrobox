"""Devices, credentials and jobs."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field, model_validator

from .platforms import Platform, spec

NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$"
MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}$")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_mac(mac: str) -> str:
    if not MAC_RE.match(mac.strip()):
        raise ValueError(f"not a MAC address: {mac!r}")
    return mac.strip().replace("-", ":").upper()


class Transport(str, Enum):
    ssh = "ssh"
    serial = "serial"
    mac = "mac"  # MikroTik MAC-Telnet, the layer-2 login Winbox uses for MAC connections


class Credentials(BaseModel):
    username: str = "admin"
    password: str = ""
    # RouterOS 7 makes you set a password on first login. Used only if that prompt appears.
    new_password: Optional[str] = None
    key_file: Optional[str] = None  # SSH private key path, instead of or as well as a password
    enable_password: Optional[str] = None  # Cisco/Aruba AOS-S/Dell N 'enable'; defaults to password


class Target(BaseModel):
    """Where and how to reach one device."""

    transport: Transport
    host: Optional[str] = None  # ssh
    port: int = Field(default=22, ge=1, le=65535)  # ssh
    serial_port: Optional[str] = None  # serial, e.g. /dev/ttyUSB0
    baud: int = 115200  # serial
    mac: Optional[str] = None  # mac

    @model_validator(mode="after")
    def _check(self) -> "Target":
        if self.transport == Transport.ssh and not self.host:
            raise ValueError("ssh needs host")
        if self.transport == Transport.serial and not self.serial_port:
            raise ValueError("serial needs serial_port")
        if self.transport == Transport.mac:
            if not self.mac:
                raise ValueError("mac needs mac")
            self.mac = normalize_mac(self.mac)
        return self

    def describe(self) -> str:
        if self.transport == Transport.ssh:
            return f"ssh {self.host}:{self.port}"
        if self.transport == Transport.serial:
            return f"serial {self.serial_port}@{self.baud}"
        return f"mac {self.mac}"


class Device(BaseModel):
    name: str = Field(pattern=NAME_PATTERN)
    platform: Platform = Platform.routeros
    model: str = ""  # free text, e.g. "hAP ax2" or "CRS326"
    target: Target
    credentials: Credentials = Field(default_factory=Credentials)
    template: Optional[str] = None  # default template for this device
    vars: dict[str, str] = Field(default_factory=dict)
    last_deployed: Optional[str] = None
    last_status: Optional[str] = None

    @model_validator(mode="after")
    def _check_transport(self) -> "Device":
        check_transport(self.platform, self.target.transport)
        return self


def check_transport(platform: Platform, transport: "Transport") -> None:
    if transport == Transport.mac and not spec(platform).mac_telnet:
        raise ValueError(f"MAC-Telnet only works with MikroTik, not {spec(platform).label}")


class Action(str, Enum):
    deploy = "deploy"  # push a config template
    reset = "reset"  # factory reset
    backup = "backup"  # pull the running config and save it as a template


class BackupOptions(BaseModel):
    reset_after: bool = False  # factory reset once the backup is saved and checked
    templatize_hostname: bool = False  # save the hostname as {{name}} for reuse on other devices


class ResetOptions(BaseModel):
    keep_defaults: bool = False  # False wipes to an empty config (no-defaults=yes)
    keep_users: bool = False
    # Optional template run once after the reset (run-after-reset), e.g. to set a mgmt IP.
    run_after_reset: Optional[str] = None


class Mode(str, Enum):
    parallel = "parallel"  # all devices at once
    sequential = "sequential"  # one at a time


class ItemStatus(str, Enum):
    pending = "pending"
    waiting = "waiting"  # sequential job waiting for you to plug in the next device
    running = "running"
    ok = "ok"
    failed = "failed"
    skipped = "skipped"


class JobItem(BaseModel):
    index: int
    device: str
    target: Target
    template: Optional[str] = None
    status: ItemStatus = ItemStatus.pending
    error: Optional[str] = None
    result: Optional[str] = None  # e.g. the template a backup was saved as
    started: Optional[str] = None
    finished: Optional[str] = None


class JobStatus(str, Enum):
    running = "running"
    waiting = "waiting"
    done = "done"
    failed = "failed"
    cancelled = "cancelled"


class Job(BaseModel):
    id: int
    created: str = Field(default_factory=now)
    action: Action = Action.deploy
    reset: Optional[ResetOptions] = None
    backup: Optional[BackupOptions] = None
    mode: Mode
    pause_between: bool = False
    continue_on_error: bool = False
    dry_run: bool = False
    status: JobStatus = JobStatus.running
    items: list[JobItem] = Field(default_factory=list)


class State(BaseModel):
    devices: dict[str, Device] = Field(default_factory=dict)
    jobs: list[Job] = Field(default_factory=list)
    next_job_id: int = 1
