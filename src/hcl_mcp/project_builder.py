"""Offline HCL 3.0.1-style .net import writer; never starts HCL or a VM.

Format observations: furoute/H3C-Networking-Virtual at
12dd667692a4b98fbab8eea0f112c9b9b53467bc. See docs/NATIVE_PROJECTS.md.
Only observed model/port spellings are advertised; this is not a full hardware catalog.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import tempfile
import unicodedata
from collections import defaultdict
from copy import deepcopy
from pathlib import Path
from xml.etree import ElementTree as ET

from configobj import ConfigObj
from filelock import FileLock, Timeout

from hcl_mcp.errors import DomainError
from hcl_mcp.project_models import ProjectGenerate, ProjectRequest
from hcl_mcp.projects import inspect_hcl
from hcl_mcp.storage import digest

FORMAT = "hcl-net-3.0.1"
CATALOG_VERSION = "observed-1"
SOURCE = "https://github.com/furoute/H3C-Networking-Virtual/tree/12dd667692a4b98fbab8eea0f112c9b9b53467bc"
CATALOG = {
    "S6850": {
        "slot0": "S5800 384",
        "ports": [
            "GE_0/1",
            "GE_0/2",
            "GE_0/3",
            "GE_0/4",
            "XGE_0/49",
            "XGE_0/50",
            "XGE_0/51",
            "XGE_0/52",
            "FGE_0/53",
            "FGE_0/54",
        ],
    },
    "S5820V2-54QS-GE": {"slot0": "S5800 384", "ports": ["GE_0/1", "GE_0/2", "GE_0/3"]},
    "VSR-88": {"slot0": "MSR36 1024", "ports": ["GE_0/0", "GE_0/1", "GE_0/2"]},
    "PC": {"slot0": "PC 250", "ports": ["GE_0/1"]},
    "F1060": {
        "slot0": "F1060 4096",
        "ports": ["GE_0/0", "GE_0/20", "GE_0/21", "GE_0/22", "GE_0/23"],
    },
}
NOTICE = (
    "Offline native .net import artifacts only. HCL GUI opening, installed images, VM lifecycle, "
    "CLI mappings and traffic are unverified. project.json is workbench companion metadata, "
    "not a claimed complete vendor project schema. Import the .net file in HCL."
)


def catalog():
    return {
        "format": FORMAT,
        "catalog_version": CATALOG_VERSION,
        "models": [{"model": name, **deepcopy(fields)} for name, fields in CATALOG.items()],
        "ports_scope": "observed_subset_only",
        "format_source": SOURCE,
        "hcl_runtime_verified": False,
        "notice": NOTICE,
    }


def _prepare(settings, raw):
    request = ProjectRequest.model_validate(raw)
    if not Path(request.output_parent).is_absolute():
        raise DomainError(
            "OUTPUT_PARENT_INVALID", "output_parent must be an absolute directory path"
        )
    try:
        parent = settings.allowed_path(request.output_parent)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise DomainError(
            "OUTPUT_PARENT_INVALID", "Create output_parent as an authorized directory first"
        ) from exc
    if not parent.is_dir():
        raise DomainError("OUTPUT_PARENT_INVALID", "output_parent must be an existing directory")
    request.output_parent = str(parent)
    for device in request.devices:
        if device.model not in CATALOG:
            raise DomainError(
                "UNSUPPORTED_MODEL",
                "Use hcl_get_project_catalog for observed models",
                model=device.model,
            )
    devices = {d.id: d for d in request.devices}
    for link in request.links:
        for end in (link.a, link.b):
            if end.port not in CATALOG[devices[end.device].model]["ports"]:
                raise DomainError(
                    "UNSUPPORTED_NATIVE_PORT",
                    "Port is outside the observed model subset",
                    device=end.device,
                    port=end.port,
                )
    # Explicit placements reserve their canvas area; automatic nodes skip those areas.
    positions = {}
    for d in request.devices:
        if d.x is not None:
            if any(abs(d.x - x) < 200 and abs(d.y - y) < 100 for x, y in positions.values()):
                raise DomainError(
                    "LAYOUT_OVERLAP",
                    "Explicit device centers need 200 horizontal or 100 vertical units of separation",
                )
            positions[d.id] = (d.x, d.y)
    columns = math.ceil(math.sqrt(len(request.devices)))
    index = 0
    for d in request.devices:
        if d.id in positions:
            continue
        while True:
            if request.layout == "grid":
                x, y = (index % columns) * 260.0, (index // columns) * 180.0
            else:
                radius = (
                    max(220.0, len(request.devices) * 45.0) + (index // len(request.devices)) * 180
                )
                angle = 2 * math.pi * (index % len(request.devices)) / len(request.devices)
                x, y = round(radius * math.cos(angle), 3), round(radius * math.sin(angle), 3)
            index += 1
            if all(abs(x - px) >= 200 or abs(y - py) >= 100 for px, py in positions.values()):
                positions[d.id] = (x, y)
                break
    topology = [
        d.model_dump(exclude={"x", "y"})
        | {"x": positions[d.id][0], "y": positions[d.id][1], "native_id": i + 1}
        for i, d in enumerate(request.devices)
    ]
    request_digest = digest(
        {
            "format": FORMAT,
            "catalog_version": CATALOG_VERSION,
            "catalog": CATALOG,
            "request": request.model_dump(mode="json"),
            "devices": topology,
        }
    )
    return request, parent / request.directory_name, topology, request_digest


def preview(settings, raw):
    request, target, devices, request_digest = _prepare(settings, raw)
    return {
        "format": FORMAT,
        "catalog_version": CATALOG_VERSION,
        "format_source": SOURCE,
        "project_directory": str(target),
        "project_file": str(target / (request.directory_name + ".net")),
        "destination_available": not os.path.lexists(target),
        "request_digest": request_digest,
        "devices": devices,
        "links": [link.model_dump() for link in request.links],
        "notes": [note.model_dump() for note in request.notes],
        "device_count": len(devices),
        "link_count": len(request.links),
        "hcl_runtime_verified": False,
        "gui_open_verified": False,
        "notice": NOTICE,
    }


def _net(request, target, devices, request_digest):
    # Quoting is essential for canvas notes containing #, commas or quotes.
    config = ConfigObj(interpolation=False, list_values=True, encoding="utf-8")
    config.indent_type = "    "
    config["autostart"] = "False"
    config["version"] = "3.0.1"
    config["vbox 127.0.0.1:16600"] = {"workingdir": str(target), "udp": "16000"}
    group = config["vbox 127.0.0.1:16600"]
    by_id = {d["id"]: d for d in devices}
    for device in devices:
        # Locally administered unicast MAC, deterministic for an exact reviewed request.
        mac = b"\x02" + hashlib.sha256(f"{request_digest}:{device['id']}".encode()).digest()[:5]
        fields = {
            "image": ".",
            "device_id": str(device["native_id"]),
            "bridge_mac": "-".join(f"{b:02x}" for b in mac),
            "slot0": CATALOG[device["model"]]["slot0"],
        }
        for link in request.links:
            for own, peer in ((link.a, link.b), (link.b, link.a)):
                if own.device == device["id"]:
                    fields[own.port] = f"{by_id[peer.device]['name']} {peer.port}"
        if device["model"] != "S6850":
            fields["symbol"] = device["model"]
        fields.update(x=str(device["x"]), y=str(device["y"]), z="5.0")
        group[f"{device['model']} {device['name']}"] = fields
    config["GNS3-DATA"] = {"m11": "1.0", "m22": "1.0"}
    for i, note in enumerate(request.notes, 1):
        config["GNS3-DATA"][f"NOTE {i}"] = {
            "text": note.text,
            "x": str(note.x),
            "y": str(note.y),
            "font": "Arial,14,-1,5,50,0,0,0,0,0",
            "z": "6.0",
        }
    return b"\r\n".join(config.write()) + b"\r\n"


def _svg(devices, links, notes):
    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ns = "{http://www.w3.org/2000/svg}"
    root = ET.Element(ns + "svg", {"role": "img", "aria-label": "Offline HCL topology preview"})
    bounds = []

    def text(x, y, value, size=12):
        ET.SubElement(
            root,
            ns + "text",
            {
                "x": str(x),
                "y": str(y),
                "text-anchor": "middle",
                "font-family": "monospace",
                "font-size": str(size),
                "fill": "#172b4d",
            },
        ).text = value
        # Conservative glyph bounds, including full-width CJK, rather than center points.
        units = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1 for c in value)
        half = units * size / 2
        bounds.extend(((x - half, y - size), (x + half, y + size * 0.3)))

    def lines(value, limit):
        result, current, units = [], "", 0
        for c in value:
            width = 2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
            if current and units + width > limit:
                result.append(current)
                current, units = "", 0
            current += c
            units += width
        return [*result, current]

    by_id = {d["id"]: d for d in devices}
    pairs = defaultdict(list)
    for link in links:
        pairs[tuple(sorted((link.a.device, link.b.device)))].append(link)
    for (first, second), group in pairs.items():
        a, b = by_id[first], by_id[second]
        ax, ay, bx, by = a["x"], a["y"], b["x"], b["y"]
        length = math.hypot(bx - ax, by - ay)
        nx, ny = -(by - ay) / length, (bx - ax) / length
        labels = []
        for link in group:
            own, peer = (link.a, link.b) if link.a.device == first else (link.b, link.a)
            labels.append(f"{own.port} ↔ {peer.port}")
        # Separate both curves and their horizontal labels, even for vertical device pairs.
        spacing = max(44, max(len(label) * 10 for label in labels) * abs(nx) + 24 * abs(ny))
        for i, label in enumerate(labels):
            offset = (i - (len(group) - 1) / 2) * spacing
            mx, my = (ax + bx) / 2 + nx * offset, (ay + by) / 2 + ny * offset
            stroke = {"stroke": "#64748b", "stroke-width": "2"}
            if len(group) == 1:
                ET.SubElement(
                    root,
                    ns + "line",
                    {
                        "x1": str(ax),
                        "y1": str(ay),
                        "x2": str(bx),
                        "y2": str(by),
                        **stroke,
                    },
                )
            else:
                cx, cy = (ax + bx) / 2 + nx * offset * 2, (ay + by) / 2 + ny * offset * 2
                ET.SubElement(
                    root,
                    ns + "path",
                    {
                        "d": f"M {ax} {ay} Q {cx} {cy} {bx} {by}",
                        "fill": "none",
                        **stroke,
                    },
                )
                bounds.append((cx, cy))
            text(mx, my - 10, label, 10)
    for d in devices:
        label = lines(d["name"], 18)
        height = max(56, len(label) * 17 + 30)
        x, y = d["x"], d["y"]
        ET.SubElement(
            root,
            ns + "rect",
            {
                "x": str(x - 85),
                "y": str(y - height / 2),
                "width": "170",
                "height": str(height),
                "rx": "6",
                "fill": "#eff6ff",
                "stroke": "#2563eb",
            },
        )
        bounds.extend(((x - 85, y - height / 2), (x + 85, y + height / 2)))
        for i, line in enumerate(label):
            text(x, y - height / 2 + 20 + i * 17, line, 14)
        text(x, y + height / 2 - 10, d["model"], 11)
    for note in notes:
        for i, line in enumerate(lines(note.text, 40)):
            text(note.x, note.y + i * 18, line)
    left, top = min(x for x, _ in bounds) - 30, min(y for _, y in bounds) - 30
    width = max(x for x, _ in bounds) - left + 30
    height = max(y for _, y in bounds) - top + 30
    root.attrib.update(
        viewBox=f"{left} {top} {width} {height}", width=str(width), height=str(height)
    )
    root.insert(
        0,
        ET.Element(
            ns + "rect",
            {
                "x": str(left),
                "y": str(top),
                "width": str(width),
                "height": str(height),
                "fill": "#ffffff",
            },
        ),
    )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def generate(settings, raw):
    args = ProjectGenerate.model_validate(raw)
    request, target, devices, request_digest = _prepare(
        settings, args.model_dump(exclude={"request_digest"})
    )
    if args.request_digest != request_digest:
        raise DomainError(
            "PROJECT_REQUEST_STALE", "Request differs from preview; preview the exact request again"
        )
    # Shared by different workbench homes writing into the same authorized parent.
    lock = target.parent / (".hcl-project-" + digest(str(target).casefold())[:24] + ".lock")
    try:
        with FileLock(str(lock), timeout=0):
            if os.path.lexists(target):
                raise DomainError(
                    "PROJECT_EXISTS", "Destination already exists; choose a new directory_name"
                )
            temporary = Path(tempfile.mkdtemp(prefix=".hcl-build-", dir=target.parent))
            try:
                net = temporary / (request.directory_name + ".net")
                net.write_bytes(_net(request, target, devices, request_digest))
                metadata = {
                    "projectInfo": {"name": request.name},
                    "deviceInfoList": [{"resourceName": d["name"]} for d in devices],
                }
                (temporary / "project.json").write_text(
                    json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                (temporary / "deviceversion.txt").write_bytes(
                    b"MSR36:b75\r\nS6850:b70\r\nF1090:b64\r\n"
                )
                (temporary / "topology.svg").write_bytes(
                    _svg(devices, request.links, request.notes)
                )
                checked = inspect_hcl(settings, net)
                expected_devices = [
                    {k: d[k] for k in ("name", "model", "native_id", "x", "y")} for d in devices
                ]
                by_id = {d["id"]: d["name"] for d in devices}
                expected_links = sorted(
                    list(
                        sorted(
                            (
                                (by_id[link.a.device], link.a.port),
                                (by_id[link.b.device], link.b.port),
                            )
                        )
                    )
                    for link in request.links
                )
                if (
                    checked["native_devices"] != expected_devices
                    or checked["native_links"] != expected_links
                ):
                    raise DomainError(
                        "PROJECT_READBACK_FAILED",
                        "Generated devices, coordinates or links differ from request",
                    )
                hashes = {
                    p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in temporary.iterdir()
                }
                receipt = preview(settings, request.model_dump()) | {
                    "status": "generated",
                    "structure_verified": True,
                    "project_hash": checked["project_hash"],
                    "files": hashes,
                    "svg_path": str(target / "topology.svg"),
                }
                receipt.pop("destination_available")
                (temporary / "generation-receipt.json").write_text(
                    json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
                # Canonical parent and cooperative lock are checked again at publication.
                if settings.allowed_path(target.parent) != target.parent or os.path.lexists(target):
                    raise DomainError("PROJECT_EXISTS", "Destination changed during generation")
                temporary.rename(target)
                return receipt
            finally:
                if temporary.exists():
                    shutil.rmtree(temporary)
    except Timeout as exc:
        raise DomainError(
            "PROJECT_BUSY", "Another build owns this destination; inspect before retrying"
        ) from exc
