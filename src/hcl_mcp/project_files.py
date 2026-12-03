"""Read-only .net parsing shared by registration and independent file validation."""

from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path

from configobj import ConfigObj, ConfigObjError

from hcl_mcp.errors import DomainError
from hcl_mcp.project_catalog import PROFILES
from hcl_mcp.project_models import ProjectFileCheck
from hcl_mcp.storage import digest

MAX_PROJECT_BYTES = 4 * 1024 * 1024
PORT = re.compile(r"[A-Za-z][A-Za-z0-9_-]*(?:/\d+)+")


def project_path(settings, raw, *, allow_directory=False):
    try:
        path = settings.allowed_path(raw)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise DomainError(
            "PROJECT_FILE_NOT_FOUND", "Specified project path does not exist"
        ) from exc
    if allow_directory and path.is_dir():
        candidates = list(path.glob("*.net"))
        if len(candidates) != 1:
            raise DomainError("PROJECT_FORMAT", "Expected exactly one .net file")
        path = settings.allowed_path(candidates[0])
    if not path.is_file() or path.suffix.lower() != ".net":
        raise DomainError("PROJECT_FORMAT", "Expected a .net file")
    return path


def read_bytes(path):
    with path.open("rb") as stream:
        data = stream.read(MAX_PROJECT_BYTES + 1)
    if len(data) > MAX_PROJECT_BYTES:
        raise DomainError("PROJECT_TOO_LARGE", "Project file exceeds 4 MiB")
    return data


def parse_net(data):
    try:
        return ConfigObj(
            data.decode("utf-8-sig").splitlines(),
            interpolation=False,
            list_values=False,
            raise_errors=True,
        )
    except (ConfigObjError, UnicodeError, RecursionError) as exc:
        raise DomainError(
            "PROJECT_FORMAT", "Cannot parse HCL .net file as UTF-8 ConfigObj"
        ) from exc


def topology_digest(version, devices, links):
    return digest(
        {
            "version": version,
            "devices": sorted(
                (
                    {k: d.get(k) for k in ("name", "model", "native_id", "x", "y", "slot0")}
                    for d in devices
                ),
                key=lambda d: d["name"],
            ),
            "links": sorted(sorted(endpoints) for endpoints in links),
        }
    )


def analyze_net(config, *, require_canvas=True, metadata_names=None):
    """Inspect every parent section, including devices misplaced outside vbox."""
    errors = []

    def issue(code, message, **details):
        errors.append({"code": code, "message": message, **details})

    groups = [s for s in config.sections if s.startswith("vbox ")]
    if len(groups) != 1:
        issue("VBOX_GROUP_COUNT", "Expected one [vbox ...] group", actual=len(groups))
    version = config.get("version")
    if not isinstance(version, str) or not version.strip():
        version = None
        if require_canvas:
            issue("VERSION_INVALID", "Expected a nonempty version field")
    if require_canvas and version == "5.10.4":
        canvas = config.get("Non-vBox-DATA")
        workdir = canvas.get("workdir") if isinstance(canvas, dict) else None
        if not isinstance(workdir, str) or not workdir.strip():
            issue("CANVAS_SECTION_INVALID", "Expected [Non-vBox-DATA] with a workdir")
        for group in groups:
            workingdir = config[group].get("workingdir")
            udp = config[group].get("udp")
            if not isinstance(workingdir, str) or not workingdir.strip():
                issue("VBOX_WORKDIR_INVALID", "Expected a vbox workingdir", section=group)
            if (
                not isinstance(udp, str)
                or not re.fullmatch(r"[0-9]{1,5}", udp)
                or not 1 <= int(udp) <= 65535
            ):
                issue(
                    "VBOX_UDP_INVALID",
                    "Expected a vbox UDP port between 1 and 65535",
                    section=group,
                )
    devices, misplaced, seen_names, native_ids = [], [], set(), set()
    stack = [((), config)]
    while stack:
        parent, section = stack.pop()
        for label in section.sections:
            fields = section[label]
            location = (*parent, label)
            stack.append((location, fields))
            direct_device = len(parent) == 1 and parent[0] in groups
            looks_like_device = "device_id" in fields or any(
                k.startswith("slot") for k in fields.scalars
            )
            if not direct_device and not looks_like_device:
                continue
            if not direct_device:
                misplaced.append({"section": label, "parent": list(parent)})
                issue(
                    "DEVICE_PARENT_INVALID",
                    "Device must be a direct child of [vbox ...]",
                    section=label,
                    parent=list(parent),
                )
                continue
            parts = label.split(" ", 1)
            if len(parts) != 2 or not all(p.strip() for p in parts):
                issue("DEVICE_LABEL_INVALID", "Expected a model and device name", section=label)
                continue
            model, name = parts
            if metadata_names is not None:
                matches = [
                    candidate for candidate in metadata_names if label.endswith(" " + candidate)
                ]
                if len(matches) != 1:
                    issue(
                        "DEVICE_LABEL_INVALID",
                        "Device metadata mapping is ambiguous",
                        section=label,
                    )
                    continue
                name = matches[0]
                model = label[: -(len(name) + 1)]
            if name.casefold() in seen_names:
                issue("DEVICE_NAME_DUPLICATE", "Device names must be unique", device=name)
                continue
            ports = {}
            for key in fields:
                if PORT.fullmatch(key):
                    ports[key] = fields[key] if isinstance(fields[key], str) else None
                elif "/" in key:
                    issue(
                        "NATIVE_PORT_INVALID", "Malformed native port name", device=name, port=key
                    )
            try:
                number = int(fields["device_id"])
                if number < 1 or number in native_ids:
                    raise ValueError
                native_ids.add(number)
            except (KeyError, ValueError, TypeError):
                number = None
                issue(
                    "DEVICE_ID_INVALID",
                    "Missing, duplicate or invalid native device ID",
                    device=name,
                )
            position = {}
            for axis in ("x", "y"):
                try:
                    value = float(fields.get(axis))
                    if not math.isfinite(value):
                        raise ValueError
                    position[axis] = value
                except (ValueError, TypeError):
                    position[axis] = None
                    if require_canvas:
                        issue(
                            "COORDINATE_INVALID",
                            "Missing or non-finite coordinate",
                            device=name,
                            axis=axis,
                        )
            slot = fields.get("slot0")
            if not isinstance(slot, str):
                slot = None
            if require_canvas and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]* [1-9]\d*", slot or ""):
                issue("SLOT_INVALID", "Missing or invalid slot0 board and memory", device=name)
            device = {
                "name": name,
                "model": model,
                "native_id": number,
                **position,
                "slot0": slot,
                "ports": ports,
                "parent": parent[0],
            }
            devices.append(device)
            seen_names.add(name.casefold())
    by_exact_name = {d["name"]: d for d in devices}
    links = set()
    for device in devices:
        for port, value in device["ports"].items():
            parts = value.rsplit(" ", 1) if isinstance(value, str) else []
            if len(parts) != 2 or not PORT.fullmatch(parts[1]):
                issue(
                    "LINK_REFERENCE_INVALID",
                    "Expected a peer name and native port",
                    device=device["name"],
                    port=port,
                    value=value,
                )
                continue
            peer, peer_port = parts
            if peer not in by_exact_name:
                issue(
                    "LINK_DANGLING",
                    "Dangling link references an unknown device",
                    device=device["name"],
                    port=port,
                    peer=peer,
                )
            elif peer == device["name"]:
                issue("LINK_SELF", "Device cannot link to itself", device=peer, port=port)
            elif by_exact_name[peer]["ports"].get(peer_port) != f"{device['name']} {port}":
                issue(
                    "LINK_ASYMMETRIC",
                    "Asymmetric HCL link",
                    device=device["name"],
                    port=port,
                    peer=peer,
                    peer_port=peer_port,
                )
            else:
                links.add(tuple(sorted(((device["name"], port), (peer, peer_port)))))
    if not devices:
        issue("NO_VBOX_DEVICES", "No vbox devices found")
    return {
        "version": version,
        "vbox_groups": groups,
        "native_devices": devices,
        "native_links": [list(e) for e in sorted(links)],
        "device_count": len(devices),
        "link_count": len(links),
        "misplaced_devices": misplaced,
        "errors": errors,
    }


def validate_file(settings, raw):
    args = ProjectFileCheck.model_validate(raw)
    if not Path(args.project_file).is_absolute():
        raise DomainError("PROJECT_PATH_INVALID", "project_file must be an absolute .net path")
    path = project_path(settings, args.project_file)
    data = read_bytes(path)
    sha = hashlib.sha256(data).hexdigest()
    try:
        config = parse_net(data)
        checked = analyze_net(config)
    except DomainError as exc:
        checked = {
            "version": None,
            "vbox_groups": [],
            "native_devices": [],
            "native_links": [],
            "device_count": 0,
            "link_count": 0,
            "misplaced_devices": [],
            "errors": [exc.as_dict()],
        }
    errors = checked["errors"]
    version = checked["version"]
    selected = PROFILES.get(version)
    warnings = []
    if selected:
        for device in checked["native_devices"]:
            model = selected["models"].get(device["model"])
            if model is None:
                warnings.append(
                    {
                        "code": "MODEL_OUTSIDE_CATALOG",
                        "device": device["name"],
                        "model": device["model"],
                    }
                )
                continue
            if (
                device["slot0"]
                and device["slot0"].strip()
                and device["slot0"].split()[0] != model["slot0"].split()[0]
            ):
                errors.append(
                    {
                        "code": "SLOT_MODEL_MISMATCH",
                        "device": device["name"],
                        "slot0": device["slot0"],
                    }
                )
            unsupported = sorted(set(device["ports"]) - set(model["ports"]))
            for port in unsupported:
                # Only slot zero is described by the installed base-board table.
                # Other declared slots can be legal extensions outside this catalog.
                slot_match = re.fullmatch(r"[A-Za-z-]+_(\d+)/(\d+)", port)
                extra_slot = (
                    slot_match
                    and slot_match[1] != "0"
                    and f"slot{slot_match[1]}"
                    in config[device["parent"]][f"{device['model']} {device['name']}"]
                )
                destination = warnings if version == "3.0.1" or extra_slot else errors
                destination.append(
                    {"code": "PORT_OUTSIDE_CATALOG", "device": device["name"], "port": port}
                )
    else:
        warnings.append({"code": "VERSION_OUTSIDE_CATALOG", "version": version})
    structure_verified = not errors
    actual_topology_digest = topology_digest(
        version, checked["native_devices"], checked["native_links"]
    )
    catalog_verified = selected is not None and not errors and not warnings
    comparisons = (
        ("VERSION_MISMATCH", args.expected_version, version),
        ("FILE_HASH_MISMATCH", args.expected_sha256, sha),
        ("TOPOLOGY_MISMATCH", args.expected_topology_digest, actual_topology_digest),
    )
    for code, expected, actual in comparisons:
        if expected is not None and expected != actual:
            errors.append({"code": code, "expected": expected, "actual": actual})
    return {
        **checked,
        "project_file": str(path),
        "file_sha256": sha,
        "file_size": len(data),
        "topology_digest": actual_topology_digest,
        "valid": not errors,
        "structure_verified": structure_verified,
        "expectations": args.model_dump(exclude={"project_file"}, exclude_none=True),
        "warnings": warnings,
        "catalog_verified": catalog_verified,
        "gui_open_verified": False,
        "hcl_runtime_verified": False,
    }
