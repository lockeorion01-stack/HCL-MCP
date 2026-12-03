"""Bounded, verified template copies; never modifies the original project."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from hcl_mcp.errors import DomainError

MAX_FILES = 2048
MAX_BYTES = 512 * 1024 * 1024


def tree_digest(root):
    root = Path(root)
    if root.is_symlink() or root.is_junction() or not root.is_dir():
        raise DomainError("TEMPLATE_INVALID", "Template must be a regular directory")
    base = root.resolve(strict=True)
    result, count, size = hashlib.sha256(), 0, 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(base):
            raise DomainError("TEMPLATE_INVALID", "Template links and junctions are not allowed")
        if path.is_dir():
            continue
        if not path.is_file():
            raise DomainError("TEMPLATE_INVALID", "Template contains a nonregular file")
        count += 1
        size += path.stat().st_size
        if count > MAX_FILES or size > MAX_BYTES:
            raise DomainError("TEMPLATE_TOO_LARGE", "Template exceeds 2048 files or 512 MiB")
        name = path.relative_to(root).as_posix().encode()
        file_hash = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                file_hash.update(block)
        result.update(len(name).to_bytes(4, "big") + name + file_hash.digest())
    return result.hexdigest()


def prepare_project(settings, profile, run_id, scenario):
    root = settings.allowed_path(profile.run_root)
    target = root / run_id
    if target.exists() or target.is_symlink() or target.is_junction():
        raise DomainError("PROJECT_EXISTS", "Run directory already exists; never overwrite it")
    source = settings.allowed_path(profile.template_path) if profile.template_path else None
    if source and tree_digest(source) != profile.template_digest:
        raise DomainError("TEMPLATE_STALE", "Registered template changed")
    target.mkdir()
    project = target / "project"
    if source:
        shutil.copytree(source, project, symlinks=True)
        if (
            tree_digest(project) != profile.template_digest
            or tree_digest(source) != profile.template_digest
        ):
            raise DomainError("TEMPLATE_STALE", "Template changed while copying")
    else:
        project.mkdir()
    # This is explicitly a software-test bundle, never an invented HCL native format.
    (target / "scenario.json").write_text(
        json.dumps(scenario.model_dump(mode="json"), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    manifest = {
        "run_id": run_id,
        "project_path": str(project),
        "format": "test-bundle",
        "template_digest": profile.template_digest,
        "project_digest": tree_digest(project),
        "hcl_runtime_verified": False,
    }
    (target / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
