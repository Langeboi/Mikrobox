"""Turn "8 Aruba switches named acc-sw-{n:02} on these ports" into devices and a job."""

from __future__ import annotations

import re
from typing import Optional

from pydantic import BaseModel, Field, model_validator

from .models import (
    Action, BackupOptions, Credentials, Device, Job, JobItem, Mode, ResetOptions, Target, Transport,
    check_transport, normalize_mac,
)
from .platforms import Platform
from .render import TemplateError, format_name

ARITH = re.compile(r"\{([^{}]*\bn\b[^{}]*)\}")
SAFE_EXPR = re.compile(r"^[\sn0-9+\-*/%()]+$")


class BulkRequest(BaseModel):
    action: Action = Action.deploy
    platform: Platform
    model: str = ""
    count: int = Field(ge=1, le=256)
    name_pattern: str = "device-{n}"
    start: int = Field(default=1, ge=0)  # first n
    template: Optional[str] = None
    vars: dict[str, str] = Field(default_factory=dict)  # values may use {n}, e.g. "10.0.0.{10+n}"
    transport: Transport
    # Serial ports, MACs or hosts ("10.0.0.5" or "10.0.0.5:2222"). May be shorter than count
    # for one-at-a-time jobs, which then reuse them in turn (one cable, many devices).
    targets: list[str] = Field(default_factory=list)
    baud: int = 115200
    ssh_port: int = 22
    credentials: Credentials = Field(default_factory=Credentials)
    mode: Mode = Mode.parallel
    pause_between: bool = False
    continue_on_error: bool = False
    dry_run: bool = False
    reset: Optional[ResetOptions] = None
    backup: Optional[BackupOptions] = None

    @model_validator(mode="after")
    def _check(self) -> "BulkRequest":
        check_transport(self.platform, self.transport)
        if self.action == Action.deploy and not self.template:
            raise ValueError("deploy needs a template")
        if not self.targets:
            raise ValueError("give at least one target (serial port, MAC or host)")
        if len(self.targets) < self.count:
            if self.mode == Mode.parallel:
                raise ValueError(
                    f"{self.count} devices at once need {self.count} targets, got {len(self.targets)}"
                )
            if not self.pause_between:
                raise ValueError("reusing a port for several devices needs pause_between")
        return self


def expand_var(value: str, n: int) -> str:
    """'10.0.0.{10+n}' -> '10.0.0.13' for n=3. Only arithmetic on n is allowed."""

    def sub(m: re.Match) -> str:
        expr = m.group(1)
        if ":" in expr:  # format spec, e.g. {n:02}
            return format_name("{" + expr + "}", n)
        if not SAFE_EXPR.match(expr):
            raise TemplateError(f"bad expression {{{expr}}} in {value!r}")
        return str(int(eval(expr, {"__builtins__": {}}, {"n": n})))  # noqa: S307 - digits/ops/n only

    return ARITH.sub(sub, value)


def expand_ports(spec: str) -> list[str]:
    """'/dev/ttyUSB0-7' -> ['/dev/ttyUSB0', ..., '/dev/ttyUSB7']; anything else is returned as-is."""
    m = re.match(r"^(.*?)(\d+)-(\d+)$", spec)
    if not m or ":" in spec:
        return [spec]
    prefix, a, b = m.group(1), int(m.group(2)), int(m.group(3))
    if b < a or b - a > 255:
        raise ValueError(f"bad range {spec!r}")
    return [f"{prefix}{i}" for i in range(a, b + 1)]


def make_target(req: BulkRequest, spec: str) -> Target:
    if req.transport == Transport.serial:
        return Target(transport=Transport.serial, serial_port=spec, baud=req.baud)
    if req.transport == Transport.mac:
        return Target(transport=Transport.mac, mac=normalize_mac(spec))
    host, port = spec, req.ssh_port
    if spec.count(":") == 1:
        host, p = spec.split(":")
        port = int(p)
    return Target(transport=Transport.ssh, host=host, port=port)


def build(req: BulkRequest) -> tuple[list[Device], Job]:
    devices: list[Device] = []
    items: list[JobItem] = []
    for i in range(req.count):
        n = req.start + i
        name = format_name(req.name_pattern, n)
        target = make_target(req, req.targets[i % len(req.targets)])
        device = Device(
            name=name,
            platform=req.platform,
            model=req.model,
            target=target,
            credentials=req.credentials,
            template=req.template,
            vars={k: expand_var(v, n) for k, v in req.vars.items()},
        )
        devices.append(device)
        items.append(JobItem(index=n, device=name, target=target, template=req.template))
    job = Job(
        id=0,
        action=req.action,
        reset=req.reset,
        backup=req.backup,
        mode=req.mode,
        pause_between=req.pause_between,
        continue_on_error=req.continue_on_error,
        dry_run=req.dry_run,
        items=items,
    )
    return devices, job


def job_for_devices(devices: list[Device], action: Action, mode: Mode, template: Optional[str],
                    **opts) -> Job:
    items = []
    for i, d in enumerate(devices, 1):
        tpl = template or d.template
        if action == Action.deploy and not tpl:
            raise ValueError(f"{d.name} has no template; pick one")
        items.append(JobItem(index=i, device=d.name, target=d.target, template=tpl))
    return Job(id=0, action=action, mode=mode, items=items, **opts)
