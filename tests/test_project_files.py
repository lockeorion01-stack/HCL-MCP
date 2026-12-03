from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from configobj import ConfigObj

from hcl_mcp.errors import DomainError

VBOX = "vbox 127.0.0.1:16600"
HEADER = f"version = 5.10.4\n[{VBOX}]\nworkingdir = None\nudp = 11000\n"
FIRST = "[[PC A]]\ndevice_id = 1\nslot0 = PC 250\nx = 0\ny = 0\nGE_0/1 = B GE_0/1\n"
SECOND = "[[Server B]]\ndevice_id = 2\nslot0 = Server 250\nx = 50\ny = 40\nGE_0/1 = A GE_0/1\n"
CANVAS = "[Non-vBox-DATA]\nworkdir = working\n"
SCENE = HEADER + FIRST + SECOND + CANVAS


def check(service, tmp_path, content, **params):
    path = tmp_path / "other.net"
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    return service.validate_project_file(project_file=str(path), **params)


def test_selected_file_without_metadata_and_independent_hashes(service, tmp_path):
    (tmp_path / "another.net").write_text("unrelated")
    actual = check(service, tmp_path, SCENE, expected_version="5.10.4")
    assert actual["valid"] and actual["catalog_verified"]
    assert actual["file_sha256"] == hashlib.sha256(SCENE.encode()).hexdigest()
    assert actual["native_links"] == [[("A", "GE_0/1"), ("B", "GE_0/1")]]
    assert not (tmp_path / "project.json").exists()
    modified = check(
        service,
        tmp_path,
        SCENE + "# saved\n",
        expected_sha256=actual["file_sha256"],
        expected_topology_digest=actual["topology_digest"],
    )
    assert modified["structure_verified"] and not modified["valid"]
    assert [e["code"] for e in modified["errors"]] == ["FILE_HASH_MISMATCH"]


@pytest.mark.parametrize(
    ("scene", "code"),
    [
        (HEADER + CANVAS, "NO_VBOX_DEVICES"),
        (HEADER + CANVAS + FIRST + SECOND, "DEVICE_PARENT_INVALID"),
        (HEADER + FIRST + CANVAS + SECOND, "DEVICE_PARENT_INVALID"),
        (SCENE.replace("B GE_0/1", "Missing GE_0/1"), "LINK_DANGLING"),
        (SCENE.replace("B GE_0/1", "B GE_0/3"), "LINK_ASYMMETRIC"),
        (SCENE.replace("B GE_0/1", "B"), "LINK_REFERENCE_INVALID"),
        (SCENE.replace("device_id = 2", "device_id = 1"), "DEVICE_ID_INVALID"),
        (SCENE.replace("GE_0/1", "GE_1/0/1"), "PORT_OUTSIDE_CATALOG"),
        (SCENE.replace("x = 50", "x = nan"), "COORDINATE_INVALID"),
        (SCENE.replace("PC 250", '" "'), "SLOT_INVALID"),
        (SCENE.replace("Server 250", "PC 250"), "SLOT_MODEL_MISMATCH"),
        (SCENE.replace("slot0 = PC 250", "[[[slot0]]]"), "SLOT_INVALID"),
        (SCENE.replace("version = 5.10.4", "[version]"), "VERSION_INVALID"),
        (SCENE.replace("udp = 11000", "udp = 99999"), "VBOX_UDP_INVALID"),
        (SCENE.replace(CANVAS, ""), "CANVAS_SECTION_INVALID"),
        (b"\xff", "PROJECT_FORMAT"),
    ],
)
def test_bad_native_files_report_specific_reason(service, tmp_path, scene, code):
    result = check(service, tmp_path, scene)
    assert not result["valid"] and not result["structure_verified"]
    assert code in {error["code"] for error in result["errors"]}


def test_declared_expansion_slot_has_limited_coverage(service, tmp_path):
    scene = SCENE.replace("GE_0/1", "GE_1/1").replace("slot0 =", "slot1 = Extra 256\nslot0 =")
    result = check(service, tmp_path, scene)
    assert result["valid"] and not result["catalog_verified"]
    assert {w["code"] for w in result["warnings"]} == {"PORT_OUTSIDE_CATALOG"}


def test_path_and_size_limits(service, tmp_path):
    for file, code in [
        ("relative.net", "PROJECT_PATH_INVALID"),
        (str(tmp_path), "PROJECT_FORMAT"),
        (str(tmp_path / "absent.net"), "PROJECT_FILE_NOT_FOUND"),
        (str(Path(__file__).resolve()), "PATH_DENIED"),
    ]:
        with pytest.raises(DomainError) as exc:
            service.validate_project_file(project_file=file)
        assert exc.value.code == code
    with pytest.raises(DomainError) as exc:
        check(service, tmp_path, b"x" * (4 * 1024 * 1024 + 1))
    assert exc.value.code == "PROJECT_TOO_LARGE"


def test_versioned_full_canvas_and_same_count_substitutions(service, tmp_path):
    request = json.loads(
        (Path(__file__).resolve().parents[1] / "examples/campus-5.10.4.json").read_text(
            encoding="utf8"
        )
    )
    request["output_parent"] = str(tmp_path)
    preview = service.preview_project(**request)
    result = service.create_project(**request, request_digest=preview["request_digest"])
    net = Path(result["project_file"])
    parsed = ConfigObj(str(net), encoding="utf8", interpolation=False)
    assert parsed.sections == [VBOX, "Non-vBox-DATA"]
    assert parsed[VBOX]["workingdir"] == "None" and parsed[VBOX]["udp"] == "11000"
    assert len(parsed[VBOX].sections) == 25 and not parsed["Non-vBox-DATA"].sections
    assert {p.name for p in net.parent.iterdir() if p.is_dir()} == {
        "DeviceConfig",
        "ConfigDisk",
        "SerialFile",
    }
    metadata = json.loads((net.parent / "project.json").read_text(encoding="utf8"))
    assert [row["resourceName"] for row in metadata["deviceInfoList"]] == [
        d["name"] for d in request["devices"]
    ]
    before = net.read_bytes()
    base = service.validate_project_file(
        project_file=str(net),
        expected_sha256=result["file_sha256"],
        expected_topology_digest=preview["topology_digest"],
    )
    assert base["valid"] and base["catalog_verified"]
    assert (base["device_count"], base["link_count"]) == (25, 34)
    links = parsed[VBOX]["S5820V2-54QS-GE Node03"]
    router = parsed[VBOX]["MSR36-20 Node01"]
    links["GE_0/1"], links["GE_0/2"] = links["GE_0/2"], links["GE_0/1"]
    router["GE_0/1"], router["GE_0/2"] = router["GE_0/2"], router["GE_0/1"]
    parsed.filename = str(tmp_path / "rewired.net")
    parsed.write()
    changed_files = [
        (tmp_path / "rewired.net").read_bytes(),
        before.replace(b"[[Server Node15]]", b"[[PC Node15]]").replace(
            b"slot0 = Server 250", b"slot0 = PC 250", 1
        ),
    ]
    for changed in changed_files:
        result = check(
            service, tmp_path, changed, expected_topology_digest=preview["topology_digest"]
        )
        assert (result["device_count"], result["link_count"]) == (25, 34)
        assert result["structure_verified"] and not result["valid"]
        assert [e["code"] for e in result["errors"]] == ["TOPOLOGY_MISMATCH"]
    assert net.read_bytes() == before
