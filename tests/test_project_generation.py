from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest
from configobj import ConfigObj
from mcp import Client
from pydantic import ValidationError

from hcl_mcp import project_builder
from hcl_mcp.errors import DomainError
from hcl_mcp.project_models import ProjectRequest
from hcl_mcp.projects import inspect_hcl, register
from hcl_mcp.server import create_server


@pytest.fixture
def request_data(tmp_path):
    return {
        "name": "Native canvas",
        "directory_name": "native-lab",
        "output_parent": str(tmp_path),
        "devices": [
            {"id": "sw1", "name": "SW1", "model": "S6850", "x": -260, "y": 0},
            {"id": "sw2", "name": "SW2", "model": "S6850", "x": 260, "y": 0},
            {"id": "pc", "name": "PC1", "model": "PC"},
        ],
        "links": [
            {
                "a": {"device": "sw1", "port": "XGE_0/49"},
                "b": {"device": "sw2", "port": "XGE_0/50"},
            },
            {"a": {"device": "sw1", "port": "GE_0/1"}, "b": {"device": "pc", "port": "GE_0/1"}},
        ],
        "notes": [{"text": 'Teaching <canvas> & "quoted" # note', "x": 0, "y": -100}],
    }


def build(service, request):
    result = service.preview_project(**request)
    return service.create_project(**request, request_digest=result["request_digest"])


def test_agent_links_choose_free_matching_ports(service, request_data):
    request = request_data | {
        "links": [
            {"a": {"device": "sw1"}, "b": {"device": "sw2"}},
            {"a": {"device": "sw1"}, "b": {"device": "pc"}},
            {"a": {"device": "sw1", "port": "XGE_0/49"}, "b": {"device": "sw2"}},
            {"a": {"device": "sw1", "port": "GE_0/1"}, "b": {"device": "sw2", "port": "GE_0/3"}},
        ]
    }
    original = copy.deepcopy(request)
    preview = service.preview_project(**request)
    assert request == original
    assert [(link["a"]["port"], link["b"]["port"]) for link in preview["links"]] == [
        ("GE_0/3", "GE_0/1"),
        ("GE_0/2", "GE_0/1"),
        ("XGE_0/49", "XGE_0/49"),
        ("GE_0/1", "GE_0/3"),
    ]
    assert service.preview_project(**request) == preview
    with pytest.raises(DomainError, match="differs from preview"):
        service.create_project(
            **(request | {"links": preview["links"]}), request_digest=preview["request_digest"]
        )
    result = build(service, request)
    assert (
        result["links"] == preview["links"]
        and result["request_digest"] == preview["request_digest"]
    )
    checked = service.validate_project_file(
        project_file=result["project_file"], expected_topology_digest=preview["topology_digest"]
    )
    assert checked["valid"] and checked["link_count"] == 4


@pytest.mark.parametrize(
    "links",
    [
        [{"a": {"device": "pc"}, "b": {"device": sw}} for sw in ("sw1", "sw2")],
        [{"a": {"device": "sw1", "port": "XGE_0/49"}, "b": {"device": "pc"}}],
    ],
)
def test_agent_unsatisfiable_ports_fail_before_writing(service, request_data, links):
    with pytest.raises(DomainError) as error:
        service.preview_project(**(request_data | {"links": links}))
    assert error.value.code == "NO_COMPATIBLE_FREE_PORT"
    assert not (Path(request_data["output_parent"]) / request_data["directory_name"]).exists()


def test_native_wire_format_and_exact_readback(service, request_data):
    before = set(Path(request_data["output_parent"]).iterdir())
    preview = service.preview_project(**request_data)
    assert set(Path(request_data["output_parent"]).iterdir()) == before
    result = build(service, request_data)
    target = Path(result["project_directory"])
    net_bytes = Path(result["project_file"]).read_bytes()
    # Fixed native grammar facts independently observed in DRNI/Project/drni.net,
    # pinned at 12dd6676: S6850, S5800 slot, XGE reciprocal references, x/y/z.
    assert b"version = 3.0.1\r\n" in net_bytes
    assert b"[vbox 127.0.0.1:16600]" in net_bytes
    assert b"[[S6850 SW1]]" in net_bytes
    assert b"slot0 = S5800 384" in net_bytes
    assert b"XGE_0/49 = SW2 XGE_0/50" in net_bytes
    assert b"XGE_0/50 = SW1 XGE_0/49" in net_bytes
    assert not net_bytes.startswith(b"\xef\xbb\xbf")
    config = ConfigObj(
        str(Path(result["project_file"])), encoding="utf-8", list_values=True, interpolation=False
    )
    group = config["vbox 127.0.0.1:16600"]
    assert group["workingdir"] == str(target)
    assert config["autostart"] == "False"
    assert config["GNS3-DATA"]["NOTE 1"]["text"] == request_data["notes"][0]["text"]
    assert (group["S6850 SW1"]["x"], group["S6850 SW1"]["y"]) == ("-260.0", "0.0")
    macs = [group[label]["bridge_mac"] for label in group.sections]
    assert len(set(macs)) == 3
    assert all(mac.startswith("02-") for mac in macs)
    checked = inspect_hcl(service.settings, result["project_file"])
    assert checked["project_hash"] == result["project_hash"]
    assert len(checked["native_links"]) == 2
    assert all(d["interfaces"] == [] for d in checked["lab"]["devices"])
    registered = register(service.settings, service.store, target)
    topology = service.get_topology(registered["id"])
    assert topology["native_devices"] == checked["native_devices"]
    assert result["structure_verified"] is True
    assert result["gui_open_verified"] is result["hcl_runtime_verified"] is False
    assert result["request_digest"] == preview["request_digest"]
    assert json.loads((target / "generation-receipt.json").read_text()) == result
    for filename, sha in result["files"].items():
        assert hashlib.sha256((target / filename).read_bytes()).hexdigest() == sha
    svg = ET.fromstring((target / "topology.svg").read_bytes())
    assert len(svg.findall("{http://www.w3.org/2000/svg}line")) == 2
    assert request_data["notes"][0]["text"] in [e.text for e in svg.iter()]


def test_digest_no_overwrite_and_source_unchanged(service, request_data):
    preview = service.preview_project(**request_data)
    changed = copy.deepcopy(request_data)
    changed["devices"][0]["x"] = -400
    with pytest.raises(DomainError, match="differs from preview"):
        service.create_project(**changed, request_digest=preview["request_digest"])
    assert not Path(preview["project_directory"]).exists()
    result = build(service, request_data)
    target = Path(result["project_directory"])
    before = {p.name: p.read_bytes() for p in target.iterdir()}
    assert service.preview_project(**request_data)["destination_available"] is False
    with pytest.raises(DomainError) as error:
        build(service, request_data)
    assert error.value.code == "PROJECT_EXISTS"
    assert {p.name: p.read_bytes() for p in target.iterdir()} == before


@pytest.mark.parametrize(
    "change",
    [
        {"directory_name": "../escape"},
        {"directory_name": "CON"},
        {"directory_name": "NUL"},
        {"name": "bad\n[section]"},
        {"devices": [{"id": "r", "name": "R", "model": "PC", "x": 1}]},
        {"devices": [{"id": "r", "name": "R", "model": "PC", "x": float("nan"), "y": 0}]},
        {
            "devices": [
                {"id": "r", "name": "R", "model": "PC"},
                {"id": "r2", "name": "r", "model": "PC"},
            ]
        },
        {
            "links": [
                {"a": {"device": "sw1", "port": "GE_0/1"}, "b": {"device": "sw1", "port": "GE_0/2"}}
            ]
        },
        {
            "links": [
                {
                    "a": {"device": "missing", "port": "GE_0/1"},
                    "b": {"device": "pc", "port": "GE_0/1"},
                }
            ]
        },
    ],
)
def test_invalid_topology_inputs(request_data, change):
    with pytest.raises(ValidationError):
        ProjectRequest.model_validate(request_data | change)


def test_port_conflicts_models_and_bounds(service, request_data):
    request = copy.deepcopy(request_data)
    request["links"].append(copy.deepcopy(request["links"][0]))
    with pytest.raises(ValidationError, match="already connected"):
        service.preview_project(**request)
    request = copy.deepcopy(request_data)
    request["devices"][0]["model"] = "MSR36-20"
    with pytest.raises(DomainError) as error:
        service.preview_project(**request)
    assert error.value.code == "UNSUPPORTED_MODEL"
    request = copy.deepcopy(request_data)
    request["links"][0]["a"]["port"] = "GE_0/999"
    with pytest.raises(DomainError) as error:
        service.preview_project(**request)
    assert error.value.code == "UNSUPPORTED_NATIVE_PORT"
    with pytest.raises(DomainError) as error:
        service.preview_project(
            **(request_data | {"output_parent": str(service.settings.home.parent.parent)})
        )
    assert error.value.code == "PATH_DENIED"
    with pytest.raises(DomainError) as error:
        service.preview_project(**(request_data | {"output_parent": "."}))
    assert error.value.code == "OUTPUT_PARENT_INVALID"


@pytest.mark.parametrize("layout", ["grid", "circle"])
def test_layout_64_nodes_deterministic_and_no_overlap(service, request_data, layout):
    request = request_data | {
        "layout": layout,
        "links": [],
        "devices": [{"id": f"pc{i}", "name": f"PC{i}", "model": "PC"} for i in range(64)],
    }
    first = service.preview_project(**request)
    assert first == service.preview_project(**request)
    positions = [(d["x"], d["y"]) for d in first["devices"]]
    for i, (x, y) in enumerate(positions):
        assert all(abs(x - px) >= 200 or abs(y - py) >= 100 for px, py in positions[:i])
    assert build(service, request)["device_count"] == 64


def test_misserialized_coordinates_do_not_publish(service, request_data, monkeypatch):
    writer = project_builder._net

    def corrupt(*args):
        return writer(*args).replace(b"x = -260.0", b"x = -999.0")

    monkeypatch.setattr(project_builder, "_net", corrupt)
    with pytest.raises(DomainError) as error:
        build(service, request_data)
    assert error.value.code == "PROJECT_READBACK_FAILED"
    parent = Path(request_data["output_parent"])
    assert not (parent / request_data["directory_name"]).exists()
    assert not list(parent.glob(".hcl-build-*"))


def test_concurrent_creation_has_one_winner(service, request_data):
    def attempt(_):
        try:
            return build(service, request_data)["status"]
        except DomainError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert results.count("generated") == 1
    assert set(results) <= {"generated", "PROJECT_BUSY", "PROJECT_EXISTS"}
    assert (
        len(
            inspect_hcl(service.settings, Path(request_data["output_parent"]) / "native-lab")[
                "native_links"
            ]
        )
        == 2
    )


def test_catalog_preview_create_through_mcp(service, request_data):
    class Local:
        def call(self, method, **params):
            return service.dispatch(method, params)

    async def scenario():
        async with Client(create_server(service.settings, client=Local())) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert len(tools) == 25
            assert tools["hcl_preview_project"].annotations.read_only_hint is True
            assert tools["hcl_create_project"].annotations.destructive_hint is False
            catalog = await client.call_tool("hcl_get_project_catalog", {"params": {}})
            assert catalog.structured_content["ports_scope"] == "observed_subset_only"
            preview = await client.call_tool("hcl_preview_project", {"params": request_data})
            assert not preview.is_error
            bad = await client.call_tool(
                "hcl_create_project", {"params": request_data | {"request_digest": "0" * 64}}
            )
            assert bad.is_error
            created = await client.call_tool(
                "hcl_create_project",
                {
                    "params": request_data
                    | {"request_digest": preview.structured_content["request_digest"]}
                },
            )
            assert not created.is_error
            assert created.structured_content["structure_verified"] is True

    asyncio.run(scenario())


def test_layout_overlap_and_partial_explicit_placement(service, request_data):
    request = copy.deepcopy(request_data)
    request["devices"][1].update(x=-200, y=0)
    with pytest.raises(DomainError) as error:
        service.preview_project(**request)
    assert error.value.code == "LAYOUT_OVERLAP"
    request["devices"][1].update(x=0, y=0)
    positions = service.preview_project(**request)["devices"]
    assert positions[2]["x"] != 0 or positions[2]["y"] != 0


def test_linked_output_parent_cannot_escape_root(service, request_data, tmp_path):
    outside = tmp_path.parent / (tmp_path.name + "-outside")
    outside.mkdir()
    link = tmp_path / "linked-root"
    try:
        if os.name == "nt":
            subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                check=True,
                capture_output=True,
            )
        else:
            link.symlink_to(outside, target_is_directory=True)
        with pytest.raises(DomainError) as error:
            service.preview_project(**(request_data | {"output_parent": str(link)}))
        assert error.value.code == "PATH_DENIED"
        assert not list(outside.iterdir())
    finally:
        if os.name == "nt":
            link.rmdir()
        else:
            link.unlink()
        outside.rmdir()


def test_cli_native_project_workflow(tmp_path, request_data):
    from hcl_mcp.config import Settings
    from hcl_mcp.worker import WorkerClient

    settings = Settings(tmp_path / "cli-home", (tmp_path,))
    settings.initialize()
    source = tmp_path / "request.json"
    source.write_text(json.dumps(request_data), encoding="utf-8")

    def cli(*args):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-m", "hcl_mcp", "--home", str(settings.home), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=40,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    try:
        assert cli("project", "catalog")["format"] == "hcl-net-3.0.1"
        preview = cli("project", "preview", str(source))
        created = cli("project", "create", str(source), "--digest", preview["request_digest"])
        assert Path(created["project_file"]).is_file()
        registered = cli("register", created["project_directory"])
        assert cli("topology", registered["id"])["native_devices"][0]["x"] == -260.0
    finally:
        WorkerClient(settings).stop()


@pytest.mark.parametrize("metadata", [[], None, {"projectInfo": []}, {"projectInfo": {"name": []}}])
def test_bad_metadata_is_isolated_from_project_listing(service, request_data, metadata):
    healthy = build(service, request_data)
    damaged = Path(request_data["output_parent"]) / "damaged"
    damaged.mkdir()
    (damaged / "bad.net").write_bytes(Path(healthy["project_file"]).read_bytes())
    if isinstance(metadata, dict):
        metadata["deviceInfoList"] = [{"resourceName": d["name"]} for d in request_data["devices"]]
    (damaged / "project.json").write_text(json.dumps(metadata), encoding="utf-8")
    with pytest.raises(DomainError) as error:
        inspect_hcl(service.settings, damaged)
    assert error.value.code == "PROJECT_FORMAT"
    discovered = service.list_projects()["discovered"]
    assert [p["path"] for p in discovered] == [healthy["project_file"]]


def test_missing_output_parent_returns_actionable_error_through_mcp(service, request_data):
    class Local:
        def call(self, method, **params):
            return service.dispatch(method, params)

    async def scenario():
        async with Client(create_server(service.settings, client=Local())) as client:
            result = await client.call_tool(
                "hcl_preview_project",
                {
                    "params": request_data
                    | {"output_parent": str(Path(request_data["output_parent"]) / "not-created")}
                },
            )
            assert result.is_error
            assert "OUTPUT_PARENT_INVALID" in str(result.content)

    asyncio.run(scenario())


@pytest.mark.parametrize("cache", ["legacy", "missing"])
def test_topology_reads_verified_source_despite_legacy_cache(service, request_data, cache):
    created = build(service, request_data)
    lab = register(service.settings, service.store, created["project_directory"])
    if cache == "legacy":
        project = service.store.get("project", lab["id"])
        project.pop("native_devices")
        service.store.put("project", lab["id"], project, lab["id"], replace=True)
    else:
        with service.store.connection() as db:
            db.execute("DELETE FROM objects WHERE kind='project' AND id=?", (lab["id"],))
    actual = inspect_hcl(service.settings, created["project_file"])
    topology = service.get_topology(lab["id"])
    assert topology["native_devices"] == actual["native_devices"]
    assert topology["native_links"] == actual["native_links"]


def test_manifest_native_topology_and_replacement_have_current_source(service, request_data):
    created = build(service, request_data)
    actual = inspect_hcl(service.settings, created["project_file"])
    lab = actual["lab"] | {"id": "mapped-lab"}
    manifest = Path(request_data["output_parent"]) / "mapped.lab.yaml"
    manifest.write_text(json.dumps(lab), encoding="utf-8")
    register(service.settings, service.store, manifest)
    topology = service.get_topology(lab["id"])
    assert topology["native_links"] == actual["native_links"]
    assert topology["native_devices"] == actual["native_devices"]
    lab.update(source_ref=None, source_revision=None)
    manifest.write_text(json.dumps(lab), encoding="utf-8")
    register(service.settings, service.store, manifest, replace=True)
    topology = service.get_topology(lab["id"])
    assert topology["source"] == "registered_manifest"
    assert "native_links" not in topology


def test_parallel_links_have_distinct_svg_geometry(service, request_data):
    request = copy.deepcopy(request_data)
    request["links"].append(
        {"a": {"device": "sw2", "port": "XGE_0/49"}, "b": {"device": "sw1", "port": "XGE_0/50"}}
    )
    created = build(service, request)
    svg = ET.parse(created["svg_path"]).getroot()
    ns = "{http://www.w3.org/2000/svg}"
    paths = svg.findall(ns + "path")
    assert len(paths) == 2
    assert len({p.attrib["d"] for p in paths}) == 2
    assert len(inspect_hcl(service.settings, created["project_file"])["native_links"]) == 3


@pytest.mark.parametrize("note", ["W" * 300, "长注释" * 100])
def test_long_labels_wrap_in_svg_and_preserve_native_text(service, request_data, note):
    request = request_data | {
        "devices": [{"id": "pc", "name": "W" * 64, "model": "PC"}],
        "links": [],
        "notes": [{"text": note, "x": 0, "y": 150}],
    }
    created = build(service, request)
    svg = ET.parse(created["svg_path"]).getroot()
    texts = svg.findall("{http://www.w3.org/2000/svg}text")
    assert "".join(t.text for t in texts if float(t.attrib["y"]) >= 150) == note
    assert max(len(t.text) for t in texts) <= 40
    left, top, width, height = map(float, svg.attrib["viewBox"].split())
    assert all(top <= float(t.attrib["y"]) <= top + height for t in texts)
    assert width <= 600
    assert height > 250
    config = ConfigObj(created["project_file"], encoding="utf-8", list_values=True)
    assert config["GNS3-DATA"]["NOTE 1"]["text"] == note
