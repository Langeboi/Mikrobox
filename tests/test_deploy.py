"""Tests for Mikrobox Deploy. No hardware needed: devices are scripted fakes."""

from __future__ import annotations

import struct
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mikrobox.deploy import runner as runner_mod
from mikrobox.deploy.api import create_app
from mikrobox.deploy.bulk import BulkRequest, build, expand_ports, expand_var
from mikrobox.deploy.config import DeploySettings
from mikrobox.deploy.console import CommandFailed, Console, LoginError
from mikrobox.deploy.discovery import parse
from mikrobox.deploy.models import Credentials, ResetOptions
from mikrobox.deploy.oxidized import import_backups
from mikrobox.deploy.platforms import Platform, spec
from mikrobox.deploy.render import TemplateError, console_lines, format_name, placeholders, render
from mikrobox.deploy.store import Store

from .fakes import FakeCisco, FakeFortiGate, FakeRouterOS

FAST = dict(command_timeout=2.0, login_timeout=4.0)


# rendering


def test_render_and_placeholders():
    t = "hostname {{name}}\nip {{ mgmt_ip }}\nagain {{name}}"
    assert placeholders(t) == ["name", "mgmt_ip"]
    assert render(t, {"name": "sw1", "mgmt_ip": "10.0.0.1"}) == "hostname sw1\nip 10.0.0.1\nagain sw1"
    with pytest.raises(TemplateError, match="mgmt_ip"):
        render(t, {"name": "x"})


def test_name_patterns_and_vars():
    assert format_name("sw-{n:02}", 3) == "sw-03"
    assert format_name("ap", 2) == "ap-2"
    assert expand_var("10.0.0.{10+n}", 3) == "10.0.0.13"
    assert expand_var("port{n:02}", 4) == "port04"
    with pytest.raises(TemplateError):
        expand_var("{n.__class__}", 1)
    assert expand_var("{other}", 1) == "{other}"  # braces without n are left alone
    assert expand_ports("/dev/ttyUSB0-2") == ["/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyUSB2"]
    assert expand_ports("10.0.0.1:22") == ["10.0.0.1:22"]


def test_routeros_lines_fold_blocks_and_continuations():
    script = (
        "# comment\n"
        "/ip address add address=10.0.0.1/24 \\\n    interface=ether1\n"
        ":if ([/system identity get name] = \"x\") do={\n"
        "  :put \"yes\"\n"
        "}\n"
        "/system identity set name=r1\n"
    )
    assert console_lines(script) == [
        "/ip address add address=10.0.0.1/24     interface=ether1",
        ':if ([/system identity get name] = "x") do={ :put "yes" }',
        "/system identity set name=r1",
    ]
    with pytest.raises(TemplateError):
        console_lines(":if (1) do={\n")


# console engine against fakes


def test_routeros_first_boot_login_and_push():
    dev = FakeRouterOS(password="")
    con = Console(dev, spec(Platform.routeros), Credentials(password="", new_password="S3cret!"), **FAST)
    con.login()
    assert dev.username == "admin+cte512w"
    assert dev.new_password == "S3cret!"
    con.run_script(["/system identity set name=r1", "/ip dns set servers=1.1.1.1"])
    assert dev.commands == ["/system identity set name=r1", "/ip dns set servers=1.1.1.1"]
    with pytest.raises(CommandFailed, match="line 1"):
        con.run_script(["/bad thing"])


def test_routeros_first_boot_without_new_password_fails_clearly():
    con = Console(FakeRouterOS(), spec(Platform.routeros), Credentials(), **FAST)
    with pytest.raises(LoginError, match="new_password"):
        con.login()


def test_routeros_wrong_password():
    con = Console(FakeRouterOS(password="right", first_boot=False), spec(Platform.routeros),
                  Credentials(password="wrong"), **FAST)
    with pytest.raises(LoginError):
        con.login()


def test_routeros_reset():
    dev = FakeRouterOS(first_boot=False)
    con = Console(dev, spec(Platform.routeros), Credentials(), **FAST)
    con.login()
    con.reset(ResetOptions())
    assert dev.commands[-1] == "/system reset-configuration skip-backup=yes no-defaults=yes keep-users=no"
    assert dev.eof


def test_cisco_enable_config_save_and_reset():
    dev = FakeCisco()
    con = Console(dev, spec(Platform.cisco_ios), Credentials(password="cisco", enable_password="secret"), **FAST)
    con.login()
    assert dev.mode == "#"
    con.run_script(["hostname core-1", "interface Gi0/1", "description uplink"])
    con.save()
    assert dev.saved and dev.hostname == "core-1"
    assert dev.commands[:4] == ["enable", "terminal length 0", "terminal width 0", "configure terminal"]
    with pytest.raises(CommandFailed, match="Invalid input"):
        con.run_script(["bogus command"])
    con.run("end")
    con.reset(ResetOptions())
    assert "write erase" in dev.commands and "reload" in dev.commands
    assert dev.eof


def test_fortigate_forced_password_change_and_reset():
    dev = FakeFortiGate()
    con = Console(dev, spec(Platform.fortios), Credentials(password="", new_password="N3w!pass"), **FAST)
    con.login()
    assert dev.new_password == "N3w!pass"
    con.run_script(["config system global", 'set hostname "fw1"', "end"])
    with pytest.raises(CommandFailed):
        con.run_script(["config system global", "set nonsense 1"])
    con.run("end")
    con.reset(ResetOptions())
    assert dev.commands[-1] == "execute factoryreset" and dev.eof


# discovery


def test_mndp_parse():
    def tlv(t, v):
        return struct.pack(">HH", t, len(v)) + v

    pkt = b"\x00\x00\x00\x01" + tlv(1, bytes.fromhex("48a98a1c22f0")) + tlv(5, b"MikroTik") \
        + tlv(7, b"7.20.4 (stable)") + tlv(12, b"hAP ax2") + tlv(17, bytes([192, 168, 88, 1]))
    n = parse(pkt)
    assert n.mac == "48:A9:8A:1C:22:F0" and n.board == "hAP ax2" and n.ipv4 == "192.168.88.1"
    assert parse(b"\x00\x00") is None


# bulk building


def test_bulk_build_and_validation():
    req = BulkRequest(platform="aruba_cx", count=3, name_pattern="acc-{n:02}", template="t",
                      vars={"ip": "10.0.0.{10+n}"}, transport="serial",
                      targets=["/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyUSB2"])
    devices, job = build(req)
    assert [d.name for d in devices] == ["acc-01", "acc-02", "acc-03"]
    assert devices[2].vars["ip"] == "10.0.0.13"
    assert job.items[1].target.serial_port == "/dev/ttyUSB1"
    with pytest.raises(ValueError, match="MikroTik"):
        BulkRequest(platform="cisco_ios", count=1, template="t", transport="mac", targets=["00:11:22:33:44:55"])
    with pytest.raises(ValueError, match="targets"):
        BulkRequest(platform="cisco_ios", count=3, template="t", transport="serial", targets=["/dev/ttyUSB0"])
    # one cable, many devices: allowed one at a time with a pause
    BulkRequest(platform="cisco_ios", count=3, template="t", transport="serial", targets=["/dev/ttyUSB0"],
                mode="sequential", pause_between=True)


# oxidized import


def _oxidized_tree(root: Path) -> None:
    (root / "switches").mkdir(parents=True)
    (root / "switches" / "core-1").write_text(
        "Building configuration...\n\nCurrent configuration : 1234 bytes\n!\nversion 15.2\n"
        "hostname core-1\n!\ninterface Gi0/1\n description uplink\n!\nend\n"
    )
    (root / "fw-hq").write_text('#config-version=FGT60F-7.4.3\nconfig system global\n    set hostname "fw-hq"\nend\n')
    (root / "rtr-1").write_text("# by RouterOS 7.20\n/system identity set name=rtr-1\n")
    (root / "mystery").write_text("whatever\n")
    (root / "router.db").write_text("core-1:ios\nfw-hq:fortios\nrtr-1:routeros\nmystery:junos\n")


def test_oxidized_import_folder(tmp_path):
    src = tmp_path / "ox"
    _oxidized_tree(src)
    store = Store(tmp_path / "data")
    res = import_backups(store, src, src / "router.db")
    names = {r["template"]: r["platform"] for r in res.imported}
    assert names == {"core-1": "cisco_ios", "fw-hq": "fortios", "rtr-1": "routeros"}
    assert [s["file"] for s in res.skipped] == ["mystery"]
    core = store.read_template("core-1")
    assert "hostname {{name}}" in core and "Building configuration" not in core
    assert not core.rstrip().endswith("end")
    assert 'set hostname "{{name}}"' in store.read_template("fw-hq")
    assert "/system identity set name={{name}}" in store.read_template("rtr-1")
    assert store.template_meta("core-1")["platform"] == "cisco_ios"
    again = import_backups(store, src, src / "router.db")
    assert not again.imported  # existing templates are kept unless overwrite


def test_oxidized_import_git(tmp_path):
    src = tmp_path / "repo"
    _oxidized_tree(src)
    git = ["git", "-C", str(src), "-c", "user.email=t@t", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", str(src)], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-qm", "backup"], check=True)
    (src / "core-1").unlink(missing_ok=True)
    store = Store(tmp_path / "data")
    res = import_backups(store, src, src / "router.db", prefix="ox-")
    assert {r["template"] for r in res.imported} == {"ox-core-1", "ox-fw-hq", "ox-rtr-1"}


# clones


def test_clone_keeps_original(tmp_path):
    store = Store(tmp_path)
    store.write_template("base", "hostname {{name}}\n")
    store.set_template_meta("base", {"platform": "cisco_ios"})
    c1 = store.clone_template("base")
    store.write_template(c1, "hostname changed\n")
    c2 = store.clone_template(c1)
    assert (c1, c2) == ("base.edit1", "base.edit2")
    assert store.read_template("base") == "hostname {{name}}\n"
    assert store.template_meta(c2) == {"platform": "cisco_ios", "clone_of": "base"}


# API and runner


@pytest.fixture
def client(tmp_path: Path):
    app = create_app(DeploySettings(data_dir=tmp_path / "data", command_timeout=2, login_timeout=4))
    with TestClient(app) as c:
        c.store = app.state.store
        yield c


def wait_job(client, job_id, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] not in ("running",):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def put_tpl(client, name, text, platform=None):
    r = client.put(f"/api/templates/{name}", json={"text": text, "platform": platform})
    assert r.status_code == 200, r.text


def test_api_devices_and_templates(client):
    r = client.post("/api/devices", json={
        "name": "fw1", "platform": "fortios", "target": {"transport": "ssh", "host": "10.0.0.1"},
        "credentials": {"username": "admin", "password": "pw"}})
    assert r.status_code == 201 and r.json()["credentials"]["password"] == "********"
    assert client.post("/api/devices", json={
        "name": "bad", "platform": "cisco_ios", "target": {"transport": "mac", "mac": "00:11:22:33:44:55"}}
    ).status_code == 422
    put_tpl(client, "edge", "hostname {{name}}\nip {{ip}}\n", "cisco_ios")
    t = client.get("/api/templates").json()
    assert t == [{"name": "edge", "placeholders": ["name", "ip"], "platform": "cisco_ios"}]
    c = client.post("/api/templates/edge/clone").json()
    assert c["name"] == "edge.edit1" and c["clone_of"] == "edge"
    assert client.get("/").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/vendor/xterm.js").status_code == 200


def test_bulk_dry_run(client):
    put_tpl(client, "acc", "hostname {{name}}\ninterface vlan 99\n ip address {{ip}}/24\n", "aruba_cx")
    r = client.post("/api/jobs/bulk", json={
        "platform": "aruba_cx", "count": 2, "name_pattern": "acc-{n}", "template": "acc",
        "vars": {"ip": "10.0.0.{10+n}"}, "transport": "serial",
        "targets": ["/dev/ttyUSB0", "/dev/ttyUSB1"], "dry_run": True})
    assert r.status_code == 201, r.text
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "done"
    log = client.get(f"/api/jobs/{j['id']}/log/2").text
    assert ">>> ip address 10.0.0.12/24" in log and ">>> write memory" in log


def test_bulk_rejects_wrong_template_platform_and_missing_values(client):
    put_tpl(client, "fw", 'set hostname "{{name}}"\n', "fortios")
    body = {"platform": "cisco_ios", "count": 1, "template": "fw", "transport": "serial",
            "targets": ["/dev/ttyUSB0"]}
    r = client.post("/api/jobs/bulk", json=body)
    assert r.status_code == 422 and "FortiGate" in r.json()["detail"]
    put_tpl(client, "needs", "hostname {{name}}\nip {{ip}}\n", "cisco_ios")
    r = client.post("/api/jobs/bulk", json={**body, "template": "needs"})
    assert r.status_code == 422 and "ip" in r.json()["detail"]


def test_parallel_deploy_against_fake_cisco(client, monkeypatch):
    fakes = {}

    def fake_open(target, creds, settings, login_suffix="", term="dumb"):
        dev = FakeCisco()
        fakes[target.serial_port] = dev
        return dev, True

    monkeypatch.setattr(runner_mod, "open_stream", fake_open)
    put_tpl(client, "edge", "! edge\nhostname {{name}}\ninterface Gi0/1\n description {{desc}}\n", "cisco_ios")
    r = client.post("/api/jobs/bulk", json={
        "platform": "cisco_ios", "count": 3, "name_pattern": "edge-{n}", "template": "edge",
        "vars": {"desc": "uplink {n}"}, "transport": "serial",
        "targets": ["/dev/ttyUSB0", "/dev/ttyUSB1", "/dev/ttyUSB2"],
        "credentials": {"password": "cisco", "enable_password": "secret"}, "mode": "parallel"})
    assert r.status_code == 201, r.text
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "done", [i["error"] for i in j["items"]]
    dev = fakes["/dev/ttyUSB1"]
    assert dev.hostname == "edge-2" and dev.saved
    assert "description uplink 2" in dev.commands
    assert client.get("/api/devices/edge-2").json()["last_status"] == "deploy ok"


def test_sequential_with_pause_and_failure_retry(client, monkeypatch):
    calls = []

    def fake_open(target, creds, settings, login_suffix="", term="dumb"):
        calls.append(target.serial_port)
        return FakeCisco(password="cisco" if len(calls) != 2 else "nope"), True

    monkeypatch.setattr(runner_mod, "open_stream", fake_open)
    put_tpl(client, "t", "hostname {{name}}\n", "cisco_ios")
    r = client.post("/api/jobs/bulk", json={
        "platform": "cisco_ios", "count": 3, "name_pattern": "s{n}", "template": "t", "transport": "serial",
        "targets": ["/dev/ttyUSB0"], "credentials": {"password": "cisco", "enable_password": "secret"},
        "mode": "sequential", "pause_between": True, "continue_on_error": True})
    job_id = r.json()["id"]
    for _ in range(2):
        end = time.time() + 5
        while client.get(f"/api/jobs/{job_id}").json()["status"] != "waiting":
            assert time.time() < end
            time.sleep(0.05)
        assert client.post(f"/api/jobs/{job_id}/resume").status_code == 200
    j = wait_job(client, job_id)
    assert [i["status"] for i in j["items"]] == ["ok", "failed", "ok"]
    assert j["status"] == "failed" and "login" in j["items"][1]["error"].lower()
    r = client.post(f"/api/jobs/{job_id}/retry")
    assert r.status_code == 201 and [i["device"] for i in r.json()["items"]] == ["s2"]


def test_console_websocket_reports_connect_errors(client, tmp_path):
    client.post("/api/devices", json={
        "name": "r1", "platform": "routeros",
        "target": {"transport": "serial", "serial_port": str(tmp_path / "no-such-port")}})
    with client.websocket_connect("/api/devices/r1/console") as ws:
        assert "Could not connect" in ws.receive_text()


def test_backup_then_reset_cisco(client, monkeypatch):
    fakes = []

    def fake_open(target, creds, settings, login_suffix="", term="dumb"):
        fakes.append(FakeCisco(hostname="old-sw"))
        return fakes[-1], True

    monkeypatch.setattr(runner_mod, "open_stream", fake_open)
    client.post("/api/devices", json={
        "name": "old-sw", "platform": "cisco_ios", "target": {"transport": "serial", "serial_port": "/dev/ttyUSB0"},
        "credentials": {"password": "cisco", "enable_password": "secret"}})
    r = client.post("/api/jobs", json={"devices": ["old-sw"], "action": "backup",
                                       "backup": {"reset_after": True, "templatize_hostname": True}})
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "done", j["items"][0]["error"]
    name = j["items"][0]["result"]
    assert name.startswith("old-sw.backup-")
    tpl = client.get(f"/api/templates/{name}").json()
    assert tpl["platform"] == "cisco_ios" and "hostname {{name}}" in tpl["text"]
    assert "Building configuration" not in tpl["text"]
    assert "write erase" in fakes[0].commands and fakes[0].eof
    assert list((client.store.data_dir / "backups" / "old-sw").glob("*.cfg"))


def test_bad_backup_never_resets(client, monkeypatch):
    dev = FakeRouterOS(first_boot=False)
    dev.broken_export = True
    monkeypatch.setattr(runner_mod, "open_stream", lambda *a, **k: (dev, True))
    client.post("/api/devices", json={
        "name": "r1", "platform": "routeros", "target": {"transport": "serial", "serial_port": "/dev/ttyUSB0"}})
    r = client.post("/api/jobs", json={"devices": ["r1"], "action": "backup", "backup": {"reset_after": True}})
    j = wait_job(client, r.json()["id"])
    assert j["status"] == "failed" and "nothing saved" in j["items"][0]["error"]
    assert not any(c.startswith("/system reset") for c in dev.commands)


def test_backup_routeros(client, monkeypatch):
    dev = FakeRouterOS(first_boot=False, identity="ap-1")
    monkeypatch.setattr(runner_mod, "open_stream", lambda *a, **k: (dev, True))
    client.post("/api/devices", json={
        "name": "ap-1", "platform": "routeros", "target": {"transport": "serial", "serial_port": "/dev/ttyUSB0"}})
    j = wait_job(client, client.post("/api/jobs", json={"devices": ["ap-1"], "action": "backup"}).json()["id"])
    assert j["status"] == "done"
    text = client.get(f"/api/templates/{j['items'][0]['result']}").json()["text"]
    assert "/ip address" in text and dev.commands[-1] == "/export show-sensitive"
