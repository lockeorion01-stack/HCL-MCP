import json

import pytest
from pydantic import ValidationError

from hcl_mcp.comware import normalize_config, parse_config
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Address, Device, Endpoint, Lab, Port, Vlan
from hcl_mcp.projects import inspect_hcl, register


@pytest.mark.parametrize("value", [0, 4095, True, "10"])
def test_vlan_type_and_range(value):
    with pytest.raises(ValidationError):
        Vlan(id=value)


@pytest.mark.parametrize(
    "interface", ["GE0/0\nsave", "GE0/0;reboot", "GE0/0 | include password", "../GE"]
)
def test_cli_injection_not_an_interface(interface):
    with pytest.raises(ValidationError):
        Device(id="r1", name="R1", model="test", interfaces=[interface])


@pytest.mark.parametrize("cidr", ["10.0.0.0/24", "10.0.0.255/24", "224.0.0.1/24", "::1/128"])
def test_bad_interface_address(cidr):
    with pytest.raises(ValidationError):
        Address(interface="GigabitEthernet0/0", cidr=cidr)


def test_private_endpoints_and_port_modes():
    with pytest.raises(ValidationError):
        Endpoint(
            transport="ssh",
            host="8.8.8.8",
            port=22,
            credential_ref="cred",
            expected_sysname="R1",
            expected_version="Version 7",
        )
    with pytest.raises(ValidationError):
        Endpoint(
            transport="telnet",
            host="192.168.1.10",
            port=2001,
            console_pid=123,
            expected_sysname="R1",
            expected_version="Version 7",
        )
    with pytest.raises(ValidationError):
        Port(interface="GE0/0", mode="access", allowed_vlans=[10])
    with pytest.raises(ValidationError):
        Lab(
            id="test",
            name="Bad",
            devices=[{"id": "r1", "name": "R1", "model": "test"}],
            allowed_test_networks=["0.0.0.0/0"],
        )


def test_independent_comware_sample():
    text = """
#
sysname SW1
#
vlan 10
 name users
#
interface GigabitEthernet1/0/1
 port link-type trunk
 port trunk permit vlan 10 to 12
 undo port trunk permit vlan 1
 ip address 10.0.0.1 255.255.255.0
#
ospf 1 router-id 10.255.255.1
 area 0.0.0.0
  network 10.0.0.0 0.0.0.255
#
ip route-static 10.20.0.0 255.255.0.0 10.0.0.2 preference 70
#
return
"""
    state = parse_config(text, ["GigabitEthernet1/0/1"])
    assert state["ports"]["GigabitEthernet1/0/1"]["allowed_vlans"] == [10, 11, 12]
    assert state["addresses"]["GigabitEthernet1/0/1"] == "10.0.0.1/24"
    assert state["ospf"]["1"]["networks"] == [{"area": 0, "network": "10.0.0.0/24"}]
    assert state["routes"]["10.20.0.0/16"]["preference"] == 70
    assert normalize_config(text) == normalize_config(text.replace("\n", "\r\n"))


def test_secondary_ips_fail_closed():
    with pytest.raises(DomainError):
        parse_config(
            "interface GE0/0\n ip address 10.0.0.1 255.255.255.0\n"
            " ip address 10.0.1.1 255.255.255.0 sub",
            ["GE0/0"],
        )


def test_hcl_read_only_native_mapping(service, tmp_path):
    root = tmp_path / "native"
    root.mkdir()
    (root / "project.json").write_text(
        json.dumps(
            {
                "projectInfo": {"name": "Read-only sample"},
                "deviceInfoList": [{"resourceName": "R1"}, {"resourceName": "R2"}],
            }
        ),
        encoding="utf-8",
    )
    net = root / "sample.net"
    net.write_text(
        """[vbox localhost]
    workingdir = C:\\original
    [[MSR36 R1]]
        device_id = 1
        GE0/0 = R2 GE0/0
        unknown_field = preserve_me
    [[MSR36 R2]]
        device_id = 2
        GE0/0 = R1 GE0/0
""",
        encoding="utf-8",
    )
    before = net.read_bytes()
    result = inspect_hcl(service.settings, root)
    assert len(result["native_links"]) == 1
    assert result["lab"]["devices"][0]["interfaces"] == []
    assert result["runtime_verified"] is False
    assert net.read_bytes() == before
    registered = register(service.settings, service.store, root)
    assert service.get_topology(registered["id"])["source"] == "hcl_project_files"
    net.write_text(net.read_text().replace("preserve_me", "changed_externally"))
    with pytest.raises(DomainError) as error:
        service.get_topology(registered["id"])
    assert error.value.code == "PROJECT_STALE"
    register(service.settings, service.store, root, replace=True)
    assert service.get_topology(registered["id"])["runtime_verified"] is False
    net.write_text(net.read_text().replace("GE0/0 = R1 GE0/0", "GE0/0 = R1 GE0/1"))
    with pytest.raises(DomainError, match="Asymmetric"):
        inspect_hcl(service.settings, root)


def test_unknown_interface_and_missing_vlan(service):
    for fragment, code in [
        ({"addresses": [{"interface": "GE9/9", "cidr": "10.0.0.1/24"}]}, "UNKNOWN_INTERFACE"),
        (
            {"ports": [{"interface": "GigabitEthernet1/0/1", "mode": "access", "vlan": 99}]},
            "MISSING_VLAN",
        ),
    ]:
        with pytest.raises(DomainError) as error:
            service.create_plan(
                {"lab_id": "test-lab", "devices": [{"device_id": "sw1", **fragment}]}
            )
        assert error.value.code == code


def test_empty_intent_does_not_implicitly_save(service):
    with pytest.raises(DomainError) as error:
        service.create_plan({"lab_id": "test-lab", "devices": [{"device_id": "sw1"}]})
    assert error.value.code == "EMPTY_INTENT"


def test_path_outside_roots_is_denied(service):
    from pathlib import Path

    with pytest.raises(DomainError) as error:
        service.settings.allowed_path(Path(__file__))
    assert error.value.code == "PATH_DENIED"
