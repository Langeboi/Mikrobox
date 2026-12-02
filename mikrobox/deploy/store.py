"""Devices and job history in one JSON file; templates as .cfg text files in a folder.

Credentials are stored in plain text on the stick. Treat the stick like a password file.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

from .models import Device, Job, State

TEMPLATE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


class Store:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.path = data_dir / "state.json"
        self.templates_dir = data_dir / "templates"
        self.logs_dir = data_dir / "logs"
        self.lock = threading.RLock()
        if self.path.exists():
            self.state = State.model_validate_json(self.path.read_text())
        else:
            self.state = State()

    def save(self) -> None:
        with self.lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(self.state.model_dump_json(indent=2))
            os.replace(tmp, self.path)

    # devices

    def put_device(self, device: Device) -> None:
        with self.lock:
            self.state.devices[device.name] = device
            self.save()

    def get_device(self, name: str) -> Device:
        try:
            return self.state.devices[name]
        except KeyError:
            raise KeyError(f"no device named {name!r}") from None

    def delete_device(self, name: str) -> None:
        with self.lock:
            self.get_device(name)
            del self.state.devices[name]
            self.save()

    # templates

    def _template_path(self, name: str) -> Path:
        stem = name[:-4] if name.endswith((".cfg", ".rsc")) else name
        if not TEMPLATE_NAME.match(stem):
            raise ValueError(f"bad template name {name!r}")
        return self.templates_dir / f"{stem}.cfg"

    def list_templates(self) -> list[str]:
        if not self.templates_dir.is_dir():
            return []
        return sorted(p.stem for p in self.templates_dir.glob("*.cfg"))

    def read_template(self, name: str) -> str:
        path = self._template_path(name)
        if not path.exists():
            raise KeyError(f"no template named {name!r}")
        return path.read_text()

    def write_template(self, name: str, text: str) -> None:
        path = self._template_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def delete_template(self, name: str) -> None:
        path = self._template_path(name)
        if not path.exists():
            raise KeyError(f"no template named {name!r}")
        path.unlink()
        path.with_suffix(".json").unlink(missing_ok=True)

    def clone_template(self, name: str, new_name: str | None = None) -> str:
        """Copy a template so edits never touch the original. Returns the copy's name."""
        text = self.read_template(name)
        meta = self.template_meta(name)
        origin = meta.get("clone_of", name)  # a copy of a copy still points at the original
        if new_name is None:
            existing = set(self.list_templates())
            n = 1
            while f"{origin}.edit{n}" in existing:
                n += 1
            new_name = f"{origin}.edit{n}"
        elif new_name in self.list_templates():
            raise ValueError(f"a template named {new_name!r} already exists")
        self.write_template(new_name, text)
        self.set_template_meta(new_name, {**meta, "clone_of": origin})
        return new_name

    def template_meta(self, name: str) -> dict:
        """Sidecar info for a template: platform, where it came from."""
        meta = self._template_path(name).with_suffix(".json")
        if meta.exists():
            try:
                return json.loads(meta.read_text())
            except ValueError:
                return {}
        return {}

    def set_template_meta(self, name: str, meta: dict) -> None:
        path = self._template_path(name).with_suffix(".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(meta, indent=2))

    # jobs

    def new_job(self, job: Job) -> Job:
        with self.lock:
            job.id = self.state.next_job_id
            self.state.next_job_id += 1
            self.state.jobs.append(job)
            del self.state.jobs[:-200]  # keep the history small
            self.save()
            return job

    def get_job(self, job_id: int) -> Job:
        for job in self.state.jobs:
            if job.id == job_id:
                return job
        raise KeyError(f"no job {job_id}")

    def log_path(self, job_id: int, index: int) -> Path:
        return self.logs_dir / f"job{job_id}" / f"{index:03d}.log"
