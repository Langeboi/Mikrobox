"""Settings. Override with MIKROBOX_DEPLOY_* environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class DeploySettings:
    data_dir: Path = Path("/var/lib/mikrobox-deploy")
    mactelnet_binary: str = "mactelnet"
    serial_glob: tuple[str, ...] = ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyS[0-9]*")
    max_parallel: int = 32
    command_timeout: float = 30.0  # seconds to wait for the prompt after one command
    login_timeout: float = 60.0  # seconds to get from "connected" to a logged-in prompt

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def templates_dir(self) -> Path:
        return self.data_dir / "templates"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @classmethod
    def from_env(cls) -> "DeploySettings":
        env = os.environ
        kwargs: dict = {}
        if "MIKROBOX_DEPLOY_DATA" in env:
            kwargs["data_dir"] = Path(env["MIKROBOX_DEPLOY_DATA"])
        if "MIKROBOX_DEPLOY_MACTELNET" in env:
            kwargs["mactelnet_binary"] = env["MIKROBOX_DEPLOY_MACTELNET"]
        if "MIKROBOX_DEPLOY_MAX_PARALLEL" in env:
            kwargs["max_parallel"] = max(1, int(env["MIKROBOX_DEPLOY_MAX_PARALLEL"]))
        if "MIKROBOX_DEPLOY_TIMEOUT" in env:
            kwargs["command_timeout"] = float(env["MIKROBOX_DEPLOY_TIMEOUT"])
        return cls(**kwargs)
