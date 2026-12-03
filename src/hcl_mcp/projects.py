from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from filelock import FileLock, Timeout

from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Lab
from hcl_mcp.project_files import (
    MAX_PROJECT_BYTES,
    analyze_net,
    parse_net,
    project_path,
    read_bytes,
)
from hcl_mcp.storage import canonical, digest, now


def read_text(path):
    if path.stat().st_size > MAX_PROJECT_BYTES:
        raise DomainError("PROJECT_TOO_LARGE", "Project file exceeds 4 MiB")
    return path.read_text(encoding="utf-8-sig")


def load_data(path: Path):
    text = read_text(path)
    return json.loads(text) if path.suffix.lower() == ".json" else yaml.safe_load(text)


def inspect_hcl(settings: Settings, raw):
    """Read the observed ConfigObj HCL format; never infer CLI port mappings."""
    path = project_path(settings, raw, allow_directory=True)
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
    config = parse_net(read_bytes(path))
    checked = analyze_net(config, require_canvas=False, metadata_names=names)
    if checked["errors"]:
        raise DomainError(
            "PROJECT_FORMAT", checked["errors"][0]["message"], errors=checked["errors"]
        )
    canvas = [
        {k: d[k] for k in ("name", "model", "native_id", "x", "y")}
        for d in checked["native_devices"]
    ]
    if {d["name"] for d in canvas} != set(names):
        raise DomainError("PROJECT_FORMAT", "Device names in project.json and .net differ")
    devices = [
        {"id": f"device-{d['native_id']}", "name": d["name"], "model": d["model"], "interfaces": []}
        for d in canvas
    ]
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
    return {
        "lab": lab.model_dump(mode="json"),
        "native_devices": canvas,
        "native_links": checked["native_links"],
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
