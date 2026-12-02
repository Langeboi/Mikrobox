"""HTTP API and the web UI."""

from __future__ import annotations

import base64
import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .bulk import BulkRequest, build, job_for_devices
from .config import DeploySettings
from .discovery import discover
from .models import Action, BackupOptions, Device, ItemStatus, Mode, ResetOptions
from .oxidized import extract_archive, fetch_source, find_router_db, import_backups
from .platforms import PLATFORMS, Platform
from .render import TemplateError, placeholders
from .runner import Runner
from .store import Store
from .terminal import device_console
from .transports.serial import list_ports

STATIC = Path(__file__).parent / "static"


class TemplateBody(BaseModel):
    text: str
    platform: Optional[Platform] = None


class CloneBody(BaseModel):
    name: Optional[str] = None


class OxidizedImport(BaseModel):
    source: str  # folder on the box, or the Oxidized git repo URL
    router_db: Optional[str] = None  # path; looked for inside source when left out
    default_platform: Optional[Platform] = None
    prefix: str = ""
    templatize_hostname: bool = True
    overwrite: bool = False


class RenderBody(BaseModel):
    device: str


class JobRequest(BaseModel):
    devices: list[str]
    action: Action = Action.deploy
    template: Optional[str] = None  # overrides each device's own template
    mode: Mode = Mode.sequential
    pause_between: bool = False
    continue_on_error: bool = False
    dry_run: bool = False
    reset: Optional[ResetOptions] = None
    backup: Optional[BackupOptions] = None


def create_app(settings: DeploySettings | None = None) -> FastAPI:
    settings = settings or DeploySettings.from_env()
    store = Store(settings.data_dir)
    runner = Runner(settings, store)
    app = FastAPI(title="Mikrobox Deploy")
    app.state.store, app.state.runner = store, runner
    password = os.environ.get("MIKROBOX_DEPLOY_PASSWORD")

    @app.middleware("http")
    async def basic_auth(request: Request, call_next):
        if password:
            header = request.headers.get("authorization", "")
            ok = False
            if header.startswith("Basic "):
                try:
                    user_pw = base64.b64decode(header[6:]).decode()
                    ok = secrets.compare_digest(user_pw.split(":", 1)[-1], password)
                except (ValueError, UnicodeDecodeError):
                    ok = False
            if not ok:
                return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="deploy"'})
        return await call_next(request)

    def err(status: int, msg: str) -> JSONResponse:
        return JSONResponse({"detail": msg}, status_code=status)

    @app.exception_handler(KeyError)
    async def not_found(_, e: KeyError):
        return err(404, str(e.args[0]) if e.args else "not found")

    @app.exception_handler(TemplateError)
    async def bad_template(_, e: TemplateError):
        return err(422, str(e))

    @app.exception_handler(ValueError)
    async def bad_value(_, e: ValueError):
        return err(422, str(e))

    @app.exception_handler(subprocess.CalledProcessError)
    async def git_failed(_, e: subprocess.CalledProcessError):
        return err(422, f"git failed: {(e.stderr or '').strip()[:300]}")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.websocket("/api/devices/{name}/console")
    async def console(ws: WebSocket, name: str):
        if password and not _ws_authorized(ws, password):
            await ws.close(code=1008)
            return
        device = store.state.devices.get(name)
        if device is None:
            await ws.close(code=1008, reason="no such device")
            return
        await device_console(ws, device, settings)

    @app.get("/api/platforms")
    def platforms():
        return [
            {"id": p.name.value, "label": p.label, "mac_telnet": p.mac_telnet}
            for p in PLATFORMS.values()
        ]

    # devices

    @app.get("/api/devices")
    def devices():
        return [redact(d) for d in store.state.devices.values()]

    @app.post("/api/devices", status_code=201)
    def add_device(device: Device):
        if device.name in store.state.devices:
            return err(409, f"a device named {device.name!r} already exists")
        store.put_device(device)
        return redact(device)

    @app.get("/api/devices/{name}")
    def get_device(name: str):
        return redact(store.get_device(name))

    @app.put("/api/devices/{name}")
    def put_device(name: str, device: Device):
        old = store.state.devices.get(name)
        if old and not device.credentials.password and old.credentials.password:
            device.credentials.password = old.credentials.password  # blank keeps the old one
        if device.name != name:
            store.delete_device(name)
        store.put_device(device)
        return redact(device)

    @app.delete("/api/devices/{name}", status_code=204)
    def delete_device(name: str):
        store.delete_device(name)

    # templates

    @app.get("/api/templates")
    def templates():
        out = []
        for name in store.list_templates():
            text = store.read_template(name)
            out.append({"name": name, "placeholders": placeholders(text), **store.template_meta(name)})
        return out

    @app.get("/api/templates/{name}")
    def get_template(name: str):
        text = store.read_template(name)
        return {"name": name, "text": text, "placeholders": placeholders(text),
                **store.template_meta(name)}

    @app.put("/api/templates/{name}")
    def put_template(name: str, body: TemplateBody):
        store.write_template(name, body.text)
        if body.platform:
            meta = store.template_meta(name)
            meta["platform"] = body.platform.value
            store.set_template_meta(name, meta)
        return {"name": name, "placeholders": placeholders(body.text), **store.template_meta(name)}

    @app.post("/api/templates/{name}/clone", status_code=201)
    def clone_template(name: str, body: Optional[CloneBody] = None):
        new = store.clone_template(name, body.name if body else None)
        text = store.read_template(new)
        return {"name": new, "text": text, "placeholders": placeholders(text), **store.template_meta(new)}

    @app.post("/api/import/oxidized")
    def oxidized_import(req: OxidizedImport):
        with tempfile.TemporaryDirectory() as tmp:
            root = fetch_source(req.source, Path(tmp))
            db = Path(req.router_db) if req.router_db else find_router_db(root)
            return import_backups(store, root, db, req.default_platform, req.prefix,
                                  req.templatize_hostname, req.overwrite).to_dict()

    @app.post("/api/import/oxidized/upload")
    async def oxidized_upload(request: Request, default_platform: Optional[Platform] = None,
                              prefix: str = "", templatize_hostname: bool = True,
                              overwrite: bool = False):
        data = await request.body()
        if len(data) > 200_000_000:
            return err(413, "archive too large")
        with tempfile.TemporaryDirectory() as tmp:
            root = extract_archive(data, Path(tmp))
            return import_backups(store, root, find_router_db(root), default_platform, prefix,
                                  templatize_hostname, overwrite).to_dict()

    @app.delete("/api/templates/{name}", status_code=204)
    def delete_template(name: str):
        store.delete_template(name)

    @app.post("/api/templates/{name}/render", response_class=PlainTextResponse)
    def render_template(name: str, body: RenderBody):
        return runner.render_for(store.get_device(body.device), name, 1)

    # hardware

    @app.get("/api/ports")
    def ports():
        return list_ports(settings.serial_glob)

    @app.post("/api/discover")
    def run_discover(seconds: float = 5.0):
        return [n.to_dict() for n in discover(min(max(seconds, 1.0), 30.0))]

    # jobs

    @app.post("/api/jobs/bulk", status_code=201)
    def bulk(req: BulkRequest):
        devices, job = build(req)
        for d in devices:
            store.put_device(d)
        return runner.start(job)

    @app.post("/api/jobs", status_code=201)
    def start_job(req: JobRequest):
        devs = [store.get_device(n) for n in req.devices]
        job = job_for_devices(
            devs, req.action, req.mode, req.template, pause_between=req.pause_between,
            continue_on_error=req.continue_on_error, dry_run=req.dry_run, reset=req.reset,
            backup=req.backup,
        )
        return runner.start(job)

    @app.get("/api/jobs")
    def jobs():
        return list(reversed(store.state.jobs))

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: int):
        return store.get_job(job_id)

    @app.post("/api/jobs/{job_id}/resume")
    def resume(job_id: int):
        runner.resume(job_id)
        return store.get_job(job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: int):
        runner.cancel(job_id)
        return store.get_job(job_id)

    @app.post("/api/jobs/{job_id}/retry", status_code=201)
    def retry(job_id: int):
        old = store.get_job(job_id)
        failed = [i.device for i in old.items if i.status in (ItemStatus.failed, ItemStatus.skipped)]
        if not failed:
            return err(409, "nothing failed in that job")
        tpl = next((i.template for i in old.items if i.template), None)
        job = job_for_devices(
            [store.get_device(n) for n in failed], old.action, old.mode, tpl,
            pause_between=old.pause_between, continue_on_error=old.continue_on_error,
            reset=old.reset, backup=old.backup,
        )
        return runner.start(job)

    @app.get("/api/jobs/{job_id}/log/{index}", response_class=PlainTextResponse)
    def log(job_id: int, index: int, offset: int = 0):
        store.get_job(job_id)
        path = store.log_path(job_id, index)
        if not path.exists():
            return ""
        with path.open("rb") as f:
            f.seek(max(0, offset))
            return f.read(256_000).decode("utf-8", "replace")

    return app


def _ws_authorized(ws: WebSocket, password: str) -> bool:
    header = ws.headers.get("authorization", "")
    if not header.startswith("Basic "):
        return False
    try:
        return secrets.compare_digest(base64.b64decode(header[6:]).decode().split(":", 1)[-1], password)
    except (ValueError, UnicodeDecodeError):
        return False


def redact(device: Device) -> dict:
    d = device.model_dump()
    for k in ("password", "new_password", "enable_password"):
        if d["credentials"].get(k):
            d["credentials"][k] = "********"
    return d
