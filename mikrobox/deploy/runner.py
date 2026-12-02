"""Run deploy and reset jobs: one device at a time or many at once, each with its own log."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from .config import DeploySettings
from .console import Console, ConsoleError
from .models import (
    Action, BackupOptions, Device, ItemStatus, Job, JobItem, JobStatus, Mode, ResetOptions, Transport, now,
)
from .platforms import Platform, spec
from .render import TemplateError, render, script_lines
from .store import Store
from .transports import open_stream

AFTER_RESET_FILE = "mbdeploy-after-reset.rsc"
UPLOAD_FILE = "mbdeploy.rsc"


class JobControl:
    def __init__(self) -> None:
        self.resume = threading.Event()
        self.cancelled = threading.Event()


class Runner:
    def __init__(self, settings: DeploySettings, store: Store) -> None:
        self.settings = settings
        self.store = store
        self.controls: dict[int, JobControl] = {}

    # building jobs

    def template_values(self, device: Device, index: int) -> dict[str, object]:
        values: dict[str, object] = {"n": index, "index": index, "model": device.model,
                                     "platform": device.platform.value}
        values.update(device.vars)
        values["name"] = device.name
        return values

    def render_for(self, device: Device, template: str, index: int) -> str:
        text = self.store.read_template(template)
        return render(text, self.template_values(device, index))

    def check(self, job: Job) -> None:
        """Render every item before touching any device, so a typo fails fast."""
        for item in job.items:
            device = self.store.get_device(item.device)
            if job.action == Action.deploy:
                if not item.template:
                    raise TemplateError(f"{item.device}: no template")
                tpl_platform = self.store.template_meta(item.template).get("platform")
                if tpl_platform and tpl_platform != device.platform.value:
                    raise TemplateError(
                        f"template {item.template!r} is for {spec(tpl_platform).label}, "
                        f"but {device.name} is {spec(device.platform).label}"
                    )
                self.render_for(device, item.template, item.index)
            elif job.reset and job.reset.run_after_reset:
                if device.platform != Platform.routeros:
                    raise TemplateError("run_after_reset only works on MikroTik")
                self.render_for(device, job.reset.run_after_reset, item.index)

    def start(self, job: Job, wait: bool = False) -> Job:
        self.check(job)
        job = self.store.new_job(job)
        ctl = self.controls[job.id] = JobControl()
        t = threading.Thread(target=self._run_job, args=(job, ctl), daemon=True, name=f"job{job.id}")
        t.start()
        if wait:
            t.join()
        return job

    # control

    def resume(self, job_id: int) -> None:
        ctl = self.controls.get(job_id)
        if not ctl:
            raise KeyError(f"job {job_id} is not running")
        ctl.resume.set()

    def cancel(self, job_id: int) -> None:
        ctl = self.controls.get(job_id)
        if not ctl:
            raise KeyError(f"job {job_id} is not running")
        ctl.cancelled.set()
        ctl.resume.set()

    # running

    def _set(self, job: Job, item: Optional[JobItem] = None, **changes) -> None:
        with self.store.lock:
            for k, v in changes.items():
                setattr(item if item is not None else job, k, v)
            self.store.save()

    def _run_job(self, job: Job, ctl: JobControl) -> None:
        try:
            if job.mode == Mode.parallel:
                workers = max(1, min(self.settings.max_parallel, len(job.items)))
                with ThreadPoolExecutor(workers) as pool:
                    list(pool.map(lambda it: self._run_item(job, it, ctl), job.items))
            else:
                for n, item in enumerate(job.items):
                    if ctl.cancelled.is_set():
                        break
                    if job.pause_between and n > 0:
                        self._set(job, item, status=ItemStatus.waiting)
                        self._set(job, status=JobStatus.waiting)
                        ctl.resume.clear()
                        ctl.resume.wait()
                        if ctl.cancelled.is_set():
                            break
                        self._set(job, status=JobStatus.running)
                    ok = self._run_item(job, item, ctl)
                    if not ok and not job.continue_on_error:
                        break
        finally:
            for item in job.items:
                if item.status in (ItemStatus.pending, ItemStatus.waiting):
                    self._set(job, item, status=ItemStatus.skipped)
            if ctl.cancelled.is_set():
                status = JobStatus.cancelled
            elif any(i.status == ItemStatus.failed for i in job.items):
                status = JobStatus.failed
            else:
                status = JobStatus.done
            self._set(job, status=status)
            self.controls.pop(job.id, None)

    def _run_item(self, job: Job, item: JobItem, ctl: JobControl) -> bool:
        if ctl.cancelled.is_set():
            return False
        path = self.store.log_path(job.id, item.index)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._set(job, item, status=ItemStatus.running, started=now(), error=None)
        with path.open("a", buffering=1) as logf:
            def log(text: str) -> None:
                logf.write(text)

            try:
                device = self.store.get_device(item.device)
                log(f"### {job.action.value} {device.name} ({spec(device.platform).label}) "
                    f"via {item.target.describe()} at {now()}\n")
                if job.dry_run:
                    self._dry_run(job, item, device, log)
                else:
                    self._execute(job, item, device, log)
            except Exception as e:  # noqa: BLE001 - every failure is reported on the item
                log(f"\n### FAILED: {e}\n")
                self._set(job, item, status=ItemStatus.failed, error=str(e)[:500], finished=now())
                self._record(device_name=item.device, status="failed")
                return False
        self._set(job, item, status=ItemStatus.ok, finished=now())
        self._record(device_name=item.device, status=f"{job.action.value} ok"
                     + (" + reset" if job.backup and job.backup.reset_after and not job.dry_run else ""))
        return True

    def _record(self, device_name: str, status: str) -> None:
        with self.store.lock:
            d = self.store.state.devices.get(device_name)
            if d:
                d.last_deployed = now()
                d.last_status = status
                self.store.save()

    def _dry_run(self, job: Job, item: JobItem, device: Device, log) -> None:
        p = spec(device.platform)
        if job.action == Action.deploy:
            text = self.render_for(device, item.template, item.index)
            lines = script_lines(text, p.comment_prefixes, p.name == Platform.routeros)
            for cmd in p.config_enter:
                log(f">>> {cmd}\n")
            for line in lines:
                log(f">>> {line}\n")
            for cmd in p.config_exit:
                log(f">>> {cmd}\n")
            for step in p.save:
                log(f">>> {step.command}\n")
        else:
            if job.action == Action.backup:
                log(f">>> {p.show_config}\n")
                if job.backup and job.backup.reset_after:
                    log(">>> (factory reset after the backup is saved)\n")
            else:
                log(">>> (factory reset)\n")
        log("### dry run, nothing sent\n")

    def _execute(self, job: Job, item: JobItem, device: Device, log) -> None:
        p = spec(device.platform)
        creds = device.credentials
        stream, needs_username = open_stream(item.target, creds, self.settings, p.login_suffix)
        try:
            con = Console(stream, p, creds, log, self.settings.command_timeout,
                          self.settings.login_timeout)
            con.login(send_username=needs_username)
            if job.action == Action.reset:
                self._reset(job, item, device, con, stream)
                return
            if job.action == Action.backup:
                self._backup(job, item, device, con, stream)
                return
            text = self.render_for(device, item.template, item.index)
            if p.name == Platform.routeros and item.target.transport == Transport.ssh:
                # Upload and /import: more robust than typing for long RouterOS scripts.
                stream.upload(UPLOAD_FILE, text)
                out = con.run(f"/import file-name={UPLOAD_FILE} verbose=yes", timeout=600, check=False)
                con.run(f"/file remove {UPLOAD_FILE}", check=False)
                if "executed successfully" not in out:
                    raise ConsoleError("import failed: " + out.strip()[-300:])
            else:
                lines = script_lines(text, p.comment_prefixes, p.name == Platform.routeros)
                errors = con.run_script(lines, job.continue_on_error)
                for e in errors:
                    log(f"\n### ignored error: {e}\n")
            con.save()
            log(f"\n### done at {now()}\n")
        finally:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass

    def _backup(self, job: Job, item: JobItem, device: Device, con: Console, stream) -> None:
        from .oxidized import clean

        p = spec(device.platform)
        opts = job.backup or BackupOptions()
        out = con.run(p.show_config, timeout=300, check=False)
        if p.name == Platform.routeros and p.errors.search(out[:300]):
            out = con.run("/export", timeout=300, check=False)  # RouterOS 6 has no show-sensitive
        text = out.replace("\r", "").strip("\n") + "\n"
        problem = backup_problem(text, p)
        if problem:
            raise ConsoleError(f"backup looks wrong, nothing saved: {problem}")
        stamp = time.strftime("%Y%m%d-%H%M")
        raw = self.store.data_dir / "backups" / device.name / f"{stamp}.cfg"
        raw.parent.mkdir(parents=True, exist_ok=True)
        raw.write_text(text)
        body, warnings = clean(text, device.platform, opts.templatize_hostname)
        name = f"{device.name}.backup-{stamp}"[:63]
        self.store.write_template(name, body)
        self.store.set_template_meta(name, {"platform": device.platform.value,
                                            "source": f"backup of {device.name} at {now()}"})
        # Read back both copies before anything destructive happens.
        if raw.read_text() != text or self.store.read_template(name) != body:
            raise ConsoleError("backup could not be read back from the stick; not resetting")
        for w in warnings:
            con.log(f"\n### note: {w}\n")
        con.log(f"\n### saved {len(text.splitlines())} lines as template {name} and {raw}\n")
        self._set(job, item, result=name)
        if opts.reset_after:
            con.log("\n### backup verified; factory resetting\n")
            self._reset(job, item, device, con, stream)

    def _reset(self, job: Job, item: JobItem, device: Device, con: Console, stream) -> None:
        opts = job.reset or ResetOptions()
        after = None
        if opts.run_after_reset:
            script = self.render_for(device, opts.run_after_reset, item.index)
            if hasattr(stream, "upload"):
                stream.upload(AFTER_RESET_FILE, script)
            else:
                con.write_file(AFTER_RESET_FILE, script)
            after = AFTER_RESET_FILE
        con.reset(opts, after)
        time.sleep(0.2)
        con.log(f"\n### reset sent at {now()}; the device is rebooting\n")


def backup_problem(text: str, p) -> str | None:
    """Why a captured config should not be trusted, or None if it looks like a real config."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 3:
        return f"only {len(lines)} line(s) of output"
    if p.errors.search("\n".join(lines[:5])):
        return "the device answered with an error: " + lines[0][:120]
    if not p.config_marker.search(text):
        return "output does not look like a config"
    return None
