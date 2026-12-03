"""Bulk import of Oxidized backups as deploy templates.

Oxidized keeps one file per device, either in a git repository (output: git) or a plain
folder (output: file), optionally split into group folders. Its router.db says which model
each device is. Each backup becomes a template named after the device, tagged with our
platform, cleaned of lines a console would reject, and optionally with the hostname turned
into {{name}} so it can be rolled onto replacement hardware under any name.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from .platforms import Platform
from .store import TEMPLATE_NAME, Store

# Oxidized model name -> our platform. Unknown models are skipped unless a default is given.
MODEL_MAP: dict[str, Platform] = {
    "routeros": Platform.routeros,
    "fortios": Platform.fortios,
    "ios": Platform.cisco_ios,
    "iosxe": Platform.cisco_ios,
    "aoscx": Platform.aruba_cx,
    "procurve": Platform.aruba_aoss,
    "aosw": Platform.aruba_aoss,
    "os10": Platform.dell_os10,
    "dellos10": Platform.dell_os10,
    "dnos": Platform.dell_os10,
    "powerconnect": Platform.dell_dnos6,
    "dellnos6": Platform.dell_dnos6,
    "dnos6": Platform.dell_dnos6,
}

HOSTNAME_LINES: dict[Platform, tuple[re.Pattern, str]] = {
    Platform.routeros: (
        re.compile(r'^(/system identity set name=)("[^"]*"|\S+)', re.M),
        r"\1{{name}}",
    ),
    Platform.fortios: (re.compile(r'^(\s*set hostname )("[^"]*"|\S+)', re.M), r'\1"{{name}}"'),
}
CISCO_LIKE_HOSTNAME = (re.compile(r"^(hostname )(\S+)", re.M), r"\1{{name}}")

# Lines that are part of 'show running-config' output, not config.
NOISE = re.compile(
    r"^(Building configuration\.\.\.|Current configuration ?:.*|Running configuration:?|"
    r"!Command: .*|!Running configuration last done at:.*|!Time: .*|!Startup config saved at:.*)\s*$",
    re.M,
)
HIDDEN_SECRET = re.compile(r"<(secret|configuration) (hidden|removed)>", re.I)


@dataclass
class ImportResult:
    imported: list[dict] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"imported": self.imported, "skipped": self.skipped}


def read_router_db(path: Path, sep: str = ":", name_col: int = 0, model_col: int = 1) -> dict[str, str]:
    """name -> oxidized model, from a router.db CSV (default layout 'name:model')."""
    out: dict[str, str] = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        cols = line.split(sep)
        if len(cols) > max(name_col, model_col):
            out[cols[name_col].strip()] = cols[model_col].strip().lower()
    return out


def collect_files(source: Path) -> dict[str, str]:
    """Backups keyed by 'group/name' or 'name'. Reads a git repo's HEAD (bare or not) or a folder."""
    if ((source / "HEAD").exists() and (source / "objects").is_dir()) or (source / ".git").exists():
        return _from_git(source)
    out: dict[str, str] = {}
    for p in sorted(source.rglob("*")):
        if p.is_file() and not any(part.startswith(".") for part in p.relative_to(source).parts):
            out[str(p.relative_to(source))] = p.read_text(errors="replace")
    return out


def _from_git(repo: Path) -> dict[str, str]:
    git = ["git", "--git-dir", str(repo / ".git" if (repo / ".git").exists() else repo)]
    names = subprocess.run(git + ["ls-tree", "-r", "--name-only", "HEAD"], check=True,
                           capture_output=True, text=True).stdout.split("\n")
    out: dict[str, str] = {}
    for name in filter(None, names):
        if name.startswith(".") or "/." in name:
            continue
        out[name] = subprocess.run(git + ["show", f"HEAD:{name}"], check=True,
                                   capture_output=True).stdout.decode("utf-8", "replace")
    return out


def template_name(path_key: str, prefix: str) -> str:
    base = path_key.rsplit("/", 1)[-1]
    name = re.sub(r"[^A-Za-z0-9._-]", "_", prefix + base).strip("._-")[:63]
    if not name or not TEMPLATE_NAME.match(name):
        raise ValueError(f"cannot make a template name from {path_key!r}")
    return name


def clean(text: str, platform: Platform, templatize_hostname: bool) -> tuple[str, list[str]]:
    warnings: list[str] = []
    text = text.replace("\r\n", "\n")
    text = NOISE.sub("", text)
    if platform in (Platform.cisco_ios, Platform.aruba_aoss, Platform.dell_dnos6, Platform.dell_os10,
                    Platform.aruba_cx):
        lines = text.rstrip().split("\n")
        if lines and lines[-1].strip() == "end":
            lines.pop()  # we leave config mode ourselves
        text = "\n".join(lines) + "\n"
        if "crypto pki certificate" in text:
            warnings.append("contains certificate blocks, which may need manual handling")
    if HIDDEN_SECRET.search(text):
        warnings.append("Oxidized hid secrets in this backup; those lines will fail or set blanks")
    if templatize_hostname:
        pat, repl = HOSTNAME_LINES.get(platform, CISCO_LIKE_HOSTNAME)
        text, n = pat.subn(repl, text, count=1)
        if not n:
            warnings.append("no hostname line found to replace with {{name}}")
    return text, warnings


def fetch_source(source: str, workdir: Path) -> Path:
    """A local path, or a git URL (the Oxidized repo) cloned shallowly into workdir."""
    if re.match(r"^(https?|ssh|git)://|^[\w.-]+@[\w.-]+:", source):
        dest = workdir / "oxidized"
        subprocess.run(["git", "clone", "--depth", "1", "--quiet", source, str(dest)], check=True,
                       capture_output=True, text=True, timeout=300)
        return dest
    path = Path(source)
    if not path.is_dir():
        raise ValueError(f"{source!r} is not a folder or a git URL")
    return path


def extract_archive(data: bytes, workdir: Path) -> Path:
    """Unpack an uploaded .tar.gz/.tgz/.zip of an Oxidized folder or repo."""
    import io
    import tarfile
    import zipfile

    dest = workdir / "upload"
    dest.mkdir(parents=True, exist_ok=True)
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in z.infolist():
                target = (dest / info.filename).resolve()
                if not str(target).startswith(str(dest.resolve())):
                    raise ValueError(f"unsafe path in archive: {info.filename}")
            z.extractall(dest)
    else:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            t.extractall(dest, filter="data")
    entries = [p for p in dest.iterdir() if not p.name.startswith(".")]
    if len(entries) == 1 and entries[0].is_dir():
        return entries[0]  # archive with one top folder
    return dest


def find_router_db(root: Path) -> Optional[Path]:
    for p in [root / "router.db", *root.rglob("router.db")]:
        if p.is_file():
            return p
    return None


def import_backups(
    store: Store,
    source: Path,
    router_db: Optional[Path] = None,
    default_platform: Optional[Platform] = None,
    prefix: str = "",
    templatize_hostname: bool = True,
    overwrite: bool = False,
    only: Optional[set[str]] = None,
) -> ImportResult:
    models = read_router_db(router_db) if router_db else {}
    result = ImportResult()
    for key, text in collect_files(source).items():
        if key.rsplit("/", 1)[-1] == "router.db":
            continue
        node = key.rsplit("/", 1)[-1]
        if only and node not in only:
            continue
        model = models.get(node)
        platform = MODEL_MAP.get(model) if model else default_platform
        if platform is None:
            reason = f"unknown Oxidized model {model!r}" if model else "model unknown; give router.db or a default"
            result.skipped.append({"file": key, "reason": reason})
            continue
        try:
            name = template_name(key, prefix)
        except ValueError as e:
            result.skipped.append({"file": key, "reason": str(e)})
            continue
        if name in store.list_templates() and not overwrite:
            result.skipped.append({"file": key, "reason": f"template {name!r} exists"})
            continue
        body, warnings = clean(text, platform, templatize_hostname)
        store.write_template(name, body)
        store.set_template_meta(name, {"platform": platform.value, "source": f"oxidized:{key}"})
        result.imported.append({"file": key, "template": name, "platform": platform.value,
                                "warnings": warnings})
    return result
