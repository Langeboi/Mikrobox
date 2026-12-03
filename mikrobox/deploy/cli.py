"""mbdeploy: the command line. Works directly on the data folder; no server needed."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from .bulk import BulkRequest, build, expand_ports, job_for_devices
from .config import DeploySettings
from .models import (
    Action, BackupOptions, Credentials, Device, ItemStatus, JobStatus, Mode, ResetOptions, Target, Transport,
)
from .platforms import PLATFORMS, Platform, spec
from .render import TemplateError, placeholders
from .runner import Runner
from .store import Store

MARK = {"ok": "ok", "failed": "FAILED", "running": "running", "skipped": "skipped",
        "waiting": "waiting", "pending": "pending"}


def die(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def kv(pairs: list[str] | None) -> dict[str, str]:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            die(f"--var wants key=value, got {p!r}")
        k, v = p.split("=", 1)
        out[k.strip()] = v
    return out


def table(rows: list[list[str]], head: list[str]) -> None:
    rows = [head] + rows
    widths = [max(len(str(r[i])) for r in rows) for i in range(len(head))]
    for r in rows:
        print("  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip())


def creds_from(a) -> Credentials:
    return Credentials(username=a.user, password=a.password or "", new_password=a.new_password,
                       enable_password=a.enable_password, key_file=a.key)


def add_cred_args(p) -> None:
    p.add_argument("--user", default="admin")
    p.add_argument("--password", default="", help="blank for factory default")
    p.add_argument("--new-password", help="set if the device forces a password change")
    p.add_argument("--enable-password")
    p.add_argument("--key", help="SSH private key file")


def add_run_args(p) -> None:
    g = p.add_mutually_exclusive_group()
    g.add_argument("--parallel", action="store_true", help="all devices at once")
    g.add_argument("--one-at-a-time", action="store_true", help="default")
    p.add_argument("--wait-between", action="store_true",
                   help="pause before each device so you can plug in the next one")
    p.add_argument("--continue-on-error", action="store_true")
    p.add_argument("--dry-run", action="store_true", help="render and log, send nothing")


def add_reset_args(p) -> None:
    p.add_argument("--keep-defaults", action="store_true", help="MikroTik: keep the default config")
    p.add_argument("--keep-users", action="store_true", help="MikroTik: keep user accounts")
    p.add_argument("--run-after-reset", metavar="TEMPLATE", help="MikroTik: script run after reset")


def add_backup_args(p) -> None:
    p.add_argument("--reset-after", action="store_true",
                   help="factory reset each device once its backup is saved and checked")
    p.add_argument("--templatize", action="store_true", help="save the hostname as {{name}}")


def backup_opts(a) -> BackupOptions | None:
    if getattr(a, "reset_after", None) is None:
        return None
    return BackupOptions(reset_after=a.reset_after, templatize_hostname=a.templatize)


def follow(runner: Runner, store: Store, job_id: int) -> int:
    seen: dict[int, str] = {}
    job = store.get_job(job_id)
    print(f"job {job.id}: {job.action.value}, {len(job.items)} device(s), {job.mode.value}")
    while True:
        job = store.get_job(job_id)
        for it in job.items:
            st = it.status.value
            if seen.get(it.index) != st and st not in ("pending",):
                seen[it.index] = st
                extra = f"  {it.error}" if it.error else (f"  saved as {it.result}" if it.result else "")
                print(f"  {it.device:<20} {it.target.describe():<28} {MARK[st]}{extra}", flush=True)
        if job.status == JobStatus.waiting:
            nxt = next((i for i in job.items if i.status == ItemStatus.waiting), None)
            try:
                input(f"Plug in the next device ({nxt.device if nxt else '?'}) and press Enter "
                      f"(Ctrl-C to stop)... ")
            except (KeyboardInterrupt, EOFError):
                runner.cancel(job_id)
                print()
            else:
                runner.resume(job_id)
            time.sleep(0.3)
            continue
        if job.status not in (JobStatus.running, JobStatus.waiting) and job.id not in runner.controls:
            break
        time.sleep(0.4)
    ok = sum(i.status == ItemStatus.ok for i in job.items)
    bad = sum(i.status == ItemStatus.failed for i in job.items)
    print(f"{ok} ok, {bad} failed. Logs: {store.logs_dir / f'job{job.id}'}")
    if bad:
        print(f"Retry the failed ones: mbdeploy job retry {job.id}")
    return 1 if bad else 0


def mode_of(a) -> Mode:
    return Mode.parallel if a.parallel else Mode.sequential


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="mbdeploy", description="Push configs to network gear.")
    ap.add_argument("--data", help="data folder (default $MIKROBOX_DEPLOY_DATA or /var/lib/mikrobox-deploy)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the web UI and API")
    s.add_argument("--host", default=os.environ.get("MIKROBOX_DEPLOY_HOST", "0.0.0.0"))
    s.add_argument("--port", type=int, default=int(os.environ.get("MIKROBOX_DEPLOY_PORT", "8080")))

    sub.add_parser("ports", help="list serial ports")
    sub.add_parser("platforms", help="list supported device types")
    d = sub.add_parser("discover", help="find MikroTik devices by MAC (MNDP)")
    d.add_argument("--seconds", type=float, default=5)

    dev = sub.add_parser("device", help="manage registered devices").add_subparsers(dest="sub", required=True)
    dev.add_parser("list")
    x = dev.add_parser("show"); x.add_argument("name")
    x = dev.add_parser("rm"); x.add_argument("name")
    x = dev.add_parser("add")
    x.add_argument("name")
    x.add_argument("--platform", required=True, choices=[p.value for p in Platform])
    t = x.add_mutually_exclusive_group(required=True)
    t.add_argument("--ssh", metavar="HOST[:PORT]")
    t.add_argument("--serial", metavar="PORT")
    t.add_argument("--mac", metavar="MAC", help="MikroTik only")
    x.add_argument("--baud", type=int, default=115200)
    x.add_argument("--model", default="")
    x.add_argument("--template")
    x.add_argument("--var", action="append", metavar="KEY=VALUE")
    add_cred_args(x)

    tp = sub.add_parser("template", help="manage config templates").add_subparsers(dest="sub", required=True)
    tp.add_parser("list")
    x = tp.add_parser("show"); x.add_argument("name")
    x = tp.add_parser("rm"); x.add_argument("name")
    x = tp.add_parser("add"); x.add_argument("name"); x.add_argument("file")
    x.add_argument("--platform", choices=[p.value for p in Platform])
    x = tp.add_parser("render"); x.add_argument("name"); x.add_argument("device")
    x = tp.add_parser("edit", help="copy a template and open the copy in $EDITOR; the original stays as it is")
    x.add_argument("name"); x.add_argument("--as", dest="new_name", help="name for the copy")
    x = tp.add_parser("clone"); x.add_argument("name"); x.add_argument("new_name", nargs="?")

    imp = sub.add_parser("import", help="import backups").add_subparsers(dest="sub", required=True)
    x = imp.add_parser("oxidized", help="Oxidized folder, git repo path or git URL")
    x.add_argument("source")
    x.add_argument("--router-db", help="router.db with name:model lines (found automatically if inside source)")
    x.add_argument("--default-platform", choices=[p.value for p in Platform],
                   help="for backups whose model is unknown")
    x.add_argument("--prefix", default="", help="put this in front of every template name")
    x.add_argument("--keep-hostname", action="store_true", help="don't replace the hostname with {{name}}")
    x.add_argument("--overwrite", action="store_true")
    x.add_argument("--only", nargs="*", help="only these device names")

    for action in ("deploy", "reset", "backup"):
        x = sub.add_parser(action, help=f"{action} registered devices")
        x.add_argument("devices", nargs="+")
        if action == "deploy":
            x.add_argument("--template", help="override each device's template")
        else:
            add_reset_args(x)
        if action == "backup":
            add_backup_args(x)
        add_run_args(x)

    b = sub.add_parser("bulk", help="set up and run many new devices at once")
    b.add_argument("action", choices=["deploy", "reset", "backup"])
    b.add_argument("--platform", required=True, choices=[p.value for p in Platform])
    b.add_argument("--count", type=int, required=True)
    b.add_argument("--name", default="device-{n}", help="name pattern, e.g. 'sw-{n:02}'")
    b.add_argument("--start", type=int, default=1, help="first number for {n}")
    b.add_argument("--model", default="")
    b.add_argument("--template")
    b.add_argument("--var", action="append", metavar="KEY=VALUE", help="may use {n}, e.g. ip=10.0.0.{10+n}")
    t = b.add_mutually_exclusive_group(required=True)
    t.add_argument("--serial", nargs="+", metavar="PORT", help="ports or ranges like /dev/ttyUSB0-7")
    t.add_argument("--ssh", nargs="+", metavar="HOST[:PORT]")
    t.add_argument("--mac", nargs="+", metavar="MAC", help="MACs, or 'auto' to use discovered MikroTiks")
    b.add_argument("--baud", type=int, default=115200)
    add_cred_args(b)
    add_run_args(b)
    add_reset_args(b)
    add_backup_args(b)

    jb = sub.add_parser("job", help="job history").add_subparsers(dest="sub", required=True)
    jb.add_parser("list")
    x = jb.add_parser("show"); x.add_argument("id", type=int)
    x = jb.add_parser("log"); x.add_argument("id", type=int); x.add_argument("index", type=int)
    x = jb.add_parser("retry"); x.add_argument("id", type=int)

    a = ap.parse_args(argv)
    settings = DeploySettings.from_env()
    if a.data:
        settings.data_dir = Path(a.data)

    if a.cmd == "serve":
        import uvicorn

        from .api import create_app
        uvicorn.run(create_app(settings), host=a.host, port=a.port)
        return 0
    if a.cmd == "ports":
        from .transports.serial import list_ports
        print("\n".join(list_ports(settings.serial_glob)) or "no serial ports found")
        return 0
    if a.cmd == "platforms":
        table([[p.name.value, p.label, "yes" if p.mac_telnet else ""] for p in PLATFORMS.values()],
              ["ID", "DEVICE TYPE", "MAC-TELNET"])
        return 0
    if a.cmd == "discover":
        from .discovery import discover
        found = discover(a.seconds)
        table([[n.mac, n.identity, n.board, n.version, n.ipv4] for n in found],
              ["MAC", "IDENTITY", "BOARD", "VERSION", "IPV4"])
        return 0

    store = Store(settings.data_dir)
    runner = Runner(settings, store)
    try:
        return dispatch(a, settings, store, runner)
    except (KeyError, ValueError, TemplateError) as e:
        die(str(e.args[0]) if isinstance(e, KeyError) and e.args else str(e))
    return 1


def dispatch(a, settings, store: Store, runner: Runner) -> int:
    if a.cmd == "device":
        if a.sub == "list":
            table([[d.name, spec(d.platform).label, d.target.describe(), d.template or "",
                    d.last_status or ""] for d in store.state.devices.values()],
                  ["NAME", "TYPE", "CONNECT", "TEMPLATE", "LAST"])
        elif a.sub == "show":
            from .api import redact
            print(json.dumps(redact(store.get_device(a.name)), indent=2))
        elif a.sub == "rm":
            store.delete_device(a.name)
        else:
            if a.ssh:
                host, _, port = a.ssh.partition(":")
                target = Target(transport=Transport.ssh, host=host, port=int(port or 22))
            elif a.serial:
                target = Target(transport=Transport.serial, serial_port=a.serial, baud=a.baud)
            else:
                target = Target(transport=Transport.mac, mac=a.mac)
            d = Device(name=a.name, platform=a.platform, model=a.model, target=target,
                       credentials=creds_from(a), template=a.template, vars=kv(a.var))
            store.put_device(d)
            print(f"added {d.name} ({spec(d.platform).label}, {target.describe()})")
        return 0

    if a.cmd == "template":
        if a.sub == "list":
            table([[n, spec(m["platform"]).label if (m := store.template_meta(n)).get("platform") else "",
                    ", ".join(placeholders(store.read_template(n)))] for n in store.list_templates()],
                  ["NAME", "TYPE", "FIELDS"])
        elif a.sub == "show":
            print(store.read_template(a.name), end="")
        elif a.sub == "rm":
            store.delete_template(a.name)
        elif a.sub == "add":
            text = sys.stdin.read() if a.file == "-" else Path(a.file).read_text()
            store.write_template(a.name, text)
            if a.platform:
                store.set_template_meta(a.name, {**store.template_meta(a.name), "platform": a.platform})
            print(f"saved {a.name}; fields: {', '.join(placeholders(text)) or 'none'}")
        elif a.sub == "clone":
            print(store.clone_template(a.name, a.new_name))
        elif a.sub == "edit":
            import shutil
            import subprocess
            new = store.clone_template(a.name, a.new_name)
            editor = os.environ.get("EDITOR") or next(
                (e for e in ("nano", "vi") if shutil.which(e)), "vi")
            subprocess.call([editor, str(store.templates_dir / f"{new}.cfg")])
            print(f"edited copy saved as {new} (original {a.name} unchanged)")
            print(f"use it with: --template {new}")
        else:
            print(runner.render_for(store.get_device(a.device), a.name, 1), end="")
        return 0

    if a.cmd == "import":
        import tempfile

        from .oxidized import fetch_source, find_router_db, import_backups
        with tempfile.TemporaryDirectory() as tmp:
            root = fetch_source(a.source, Path(tmp))
            db = Path(a.router_db) if a.router_db else find_router_db(root)
            res = import_backups(store, root, db, Platform(a.default_platform) if a.default_platform else None,
                                 a.prefix, not a.keep_hostname, a.overwrite, set(a.only) if a.only else None)
        for r in res.imported:
            print(f"  imported {r['template']:<30} {spec(r['platform']).label}")
            for w in r["warnings"]:
                print(f"      note: {w}")
        for r in res.skipped:
            print(f"  skipped  {r['file']:<30} {r['reason']}")
        print(f"{len(res.imported)} imported, {len(res.skipped)} skipped")
        return 0

    if a.cmd in ("deploy", "reset", "backup"):
        devs = [store.get_device(n) for n in a.devices]
        action = Action(a.cmd)
        job = job_for_devices(
            devs, action, mode_of(a), getattr(a, "template", None), pause_between=a.wait_between,
            continue_on_error=a.continue_on_error, dry_run=a.dry_run,
            reset=reset_opts(a) if action != Action.deploy else None,
            backup=backup_opts(a) if action == Action.backup else None,
        )
        return follow(runner, store, runner.start(job).id)

    if a.cmd == "bulk":
        if a.serial:
            transport, targets = Transport.serial, [p for s in a.serial for p in expand_ports(s)]
        elif a.ssh:
            transport, targets = Transport.ssh, a.ssh
        else:
            transport, targets = Transport.mac, a.mac
            if targets == ["auto"]:
                from .discovery import discover
                found = [n for n in discover(5) if a.model.lower() in n.board.lower()]
                targets = [n.mac for n in found][: a.count]
                print(f"found {len(found)} MikroTik device(s) by MAC" + (f" matching {a.model!r}" if a.model else ""))
        req = BulkRequest(
            action=Action(a.action), platform=Platform(a.platform), model=a.model, count=a.count,
            name_pattern=a.name, start=a.start, template=a.template, vars=kv(a.var),
            transport=transport, targets=targets, baud=a.baud, credentials=creds_from(a),
            mode=mode_of(a), pause_between=a.wait_between, continue_on_error=a.continue_on_error,
            dry_run=a.dry_run, reset=reset_opts(a) if a.action != "deploy" else None,
            backup=backup_opts(a) if a.action == "backup" else None,
        )
        devices, job = build(req)
        for d in devices:
            store.put_device(d)
        return follow(runner, store, runner.start(job).id)

    if a.cmd == "job":
        if a.sub == "list":
            table([[j.id, j.created, j.action.value, len(j.items), j.status.value]
                   for j in reversed(store.state.jobs)], ["ID", "STARTED", "ACTION", "DEVICES", "STATUS"])
        elif a.sub == "show":
            j = store.get_job(a.id)
            table([[i.index, i.device, i.target.describe(), i.status.value, i.error or ""] for i in j.items],
                  ["#", "DEVICE", "CONNECT", "STATUS", "ERROR"])
        elif a.sub == "log":
            store.get_job(a.id)
            print(store.log_path(a.id, a.index).read_text(), end="")
        else:
            old = store.get_job(a.id)
            failed = [store.get_device(i.device) for i in old.items
                      if i.status in (ItemStatus.failed, ItemStatus.skipped)]
            if not failed:
                die("nothing failed in that job")
            tpl = next((i.template for i in old.items if i.template), None)
            job = job_for_devices(failed, old.action, old.mode, tpl, pause_between=old.pause_between,
                                  continue_on_error=old.continue_on_error, reset=old.reset,
                                  backup=old.backup)
            return follow(runner, store, runner.start(job).id)
        return 0
    return 1


def reset_opts(a) -> ResetOptions:
    return ResetOptions(keep_defaults=a.keep_defaults, keep_users=a.keep_users,
                        run_after_reset=a.run_after_reset)


if __name__ == "__main__":
    sys.exit(main())
