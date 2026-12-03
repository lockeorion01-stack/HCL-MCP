from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import yaml
from configobj import ConfigObj, ConfigObjError
from filelock import FileLock, Timeout

from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Lab
from hcl_mcp.storage import canonical, digest, now

MAX_PROJECT_BYTES = 4 * 1024 * 1024


def read_text(path):
    if path.stat().st_size > MAX_PROJECT_BYTES:
        raise DomainError("PROJECT_TOO_LARGE", "Project file exceeds 4 MiB")
    return path.read_text(encoding="utf-8-sig")


def load_data(path: Path):
    text = read_text(path)
    return json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)


def inspect_hcl(settings: Settings, raw):
    """Read the observed ConfigObj HCL format; never infer CLI port mappings."""
    path = settings.allowed_path(raw)
    if path.is_dir():
        candidates = list(path.glob("*.net"))
        if len(candidates) != 1:
            raise DomainError("PROJECT_FORMAT", "Expected exactly one .net file")
        path = settings.allowed_path(candidates[0])
    metadata_path = settings.allowed_path(path.parent / "project.json")
    try:
        metadata = json.loads(read_text(metadata_path))
    except (ValueError, UnicodeError) as exc:
        raise DomainError("PROJECT_FORMAT", "Cannot parse project.json as UTF-8 JSON") from exc
    if not isinstance(metadata, dict):
        raise DomainError("PROJECT_FORMAT", "project.json must contain an object")
    info = metadata.get("projectInfo", {})
    if not isinstance(info, dict):
        raise DomainError("PROJECT_FORMAT", "projectInfo must contain an object")
    title = info.get("name", path.stem)
    if not isinstance(title, str) or not 1 <= len(title) <= 120:
        raise DomainError("PROJECT_FORMAT", "Project name must contain 1..120 characters")
    rows = metadata.get("deviceInfoList")
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise DomainError("PROJECT_FORMAT", "project.json needs deviceInfoList objects")
    names = [row.get("resourceName") for row in rows]
    if any(not isinstance(n, str) for n in names) or len(names) != len(set(names)):
        raise DomainError("PROJECT_FORMAT", "Invalid/duplicate metadata device name")
    try:
        config = ConfigObj(
            read_text(path).splitlines(), interpolation=False, list_values=False, raise_errors=True
        )
    except ConfigObjError as exc:
        raise DomainError("PROJECT_FORMAT", "Cannot parse HCL .net file") from exc
    groups = [config[s] for s in config.sections if s.startswith("vbox ")]
    if len(groups) != 1:
        raise DomainError("PROJECT_FORMAT", "Expected one [vbox ...] group")
    devices, native, links = [], {}, set()
    for label in groups[0].sections:
        matches = [name for name in names if label.endswith(" " + name)]
        if len(matches) != 1:
            raise DomainError("PROJECT_FORMAT", "Device metadata mapping is ambiguous")
        name = matches[0]
        fields = dict(groups[0][label])
        try:
            number = int(fields["device_id"])
        except (KeyError, ValueError, TypeError) as exc:
            raise DomainError("PROJECT_FORMAT", "Missing/invalid device_id") from exc
        if number < 1 or number in [d["native_id"] for d in native.values()]:
            raise DomainError("PROJECT_FORMAT", "Duplicate/invalid native device ID")
        native[name] = {"native_id": number, "model": label[: -(len(name) + 1)], "fields": fields}
        devices.append(
            {
                "id": f"device-{number}",
                "name": name,
                "model": label[: -(len(name) + 1)],
                "interfaces": [],
            }
        )
    port = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:/\d+)+")
    for name, item in native.items():
        for key, value in item["fields"].items():
            if not port.fullmatch(key) or not isinstance(value, str) or " " not in value:
                continue
            peer, peer_port = value.rsplit(" ", 1)
            if peer not in native or not port.fullmatch(peer_port):
                raise DomainError("PROJECT_FORMAT", f"Dangling link on {name}/{key}")
            if native[peer]["fields"].get(peer_port) != f"{name} {key}":
                raise DomainError("PROJECT_FORMAT", "Asymmetric HCL link")
            links.add(tuple(sorted(((name, key), (peer, peer_port)))))
    if not devices:
        raise DomainError("PROJECT_FORMAT", "No vbox devices found")
    key = "hcl-" + hashlib.sha256(str(path).encode()).hexdigest()[:16]
    project_hash = digest({"metadata": metadata, "net": config.dict()})
    lab = Lab(
        id=key,
        name=title,
        backend="live",
        devices=devices,
        source_ref=str(path),
        source_revision=project_hash,
    )
    canvas = []
    for name, item in native.items():
        position = {}
        for axis in ("x", "y"):
            try:
                value = float(item["fields"].get(axis))
                position[axis] = value if math.isfinite(value) else None
            except (ValueError, TypeError):
                position[axis] = None
        canvas.append(
            {"name": name, "model": item["model"], "native_id": item["native_id"], **position}
        )
    return {
        "lab": lab.model_dump(mode="json"),
        "native_devices": canvas,
        "native_links": [list(e) for e in sorted(links)],
        "project_hash": project_hash,
        "runtime_verified": False,
        "cli_mapping_verified": False,
        "warning": "Native canvas ports are not automatically mapped to Comware interfaces",
    }


def register(settings, store, raw, *, replace=False):
    path = settings.allowed_path(raw)
    result = None
    if path.is_dir() or path.suffix.lower() == ".net":
        result = inspect_hcl(settings, path)
        lab = Lab.model_validate(result["lab"])
    else:
        lab = Lab.model_validate(load_data(path))
        if lab.source_ref:
            project = inspect_hcl(settings, lab.source_ref)
            if lab.source_revision and lab.source_revision != project["project_hash"]:
                raise DomainError(
                    "PROJECT_STALE", "Manifest source_revision does not match project"
                )
            lab.source_revision = project["project_hash"]
            result = project
    try:
        with FileLock(str(settings.home / ("lab-" + digest(lab.id)[:24] + ".lock")), timeout=0):
            with store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT body FROM objects WHERE kind='lab' AND id=?", (lab.id,)
                ).fetchone()
                if existing and not replace:
                    raise DomainError(
                        "ALREADY_EXISTS", "Use local register --replace to update a lab"
                    )
                active = db.execute(
                    "SELECT body FROM objects WHERE kind='job' AND lab_id=?", (lab.id,)
                ).fetchall()
                if any(
                    json.loads(r[0])["status"]
                    not in ("succeeded", "failed", "partial", "cancelled", "needs_attention")
                    for r in active
                ):
                    raise DomainError("LAB_BUSY", "Cannot replace a lab with an active task")
                if (
                    existing
                    and lab.backend == "demo"
                    and json.loads(existing[0]) != lab.model_dump(mode="json")
                ):
                    raise DomainError(
                        "DEMO_LAB_IMMUTABLE", "Use a new lab ID for a different simulator topology"
                    )
                db.execute(
                    "INSERT OR REPLACE INTO objects VALUES (?,?,?,?,?)",
                    ("lab", lab.id, lab.id, canonical(lab.model_dump(mode="json")), now()),
                )
                if result:
                    db.execute(
                        "INSERT OR REPLACE INTO objects VALUES (?,?,?,?,?)",
                        ("project", lab.id, lab.id, canonical(result), now()),
                    )
                else:
                    db.execute("DELETE FROM objects WHERE kind='project' AND id=?", (lab.id,))
    except Timeout as exc:
        raise DomainError("LAB_BUSY", "Cannot replace a lab during device interaction") from exc
    return lab.model_dump(mode="json")


def discover(settings):
    found = []
    for root in settings.roots:
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.lab.yaml"))[:100]:
            try:
                safe = settings.allowed_path(path)
                found.append(
                    {
                        "kind": "manifest",
                        "path": str(safe),
                        "lab_id": Lab.model_validate(load_data(safe)).id,
                    }
                )
            except (ValueError, OSError, DomainError, yaml.YAMLError):
                continue
        directories = [root, *list(root.iterdir())[:200]]
        for directory in directories:
            if not directory.is_dir() or not (directory / "project.json").is_file():
                continue
            try:
                item = inspect_hcl(settings, directory)
                found.append(
                    {"kind": "hcl", "path": item["lab"]["source_ref"], "lab_id": item["lab"]["id"]}
                )
            except (ValueError, OSError, DomainError):
                continue
    return found
