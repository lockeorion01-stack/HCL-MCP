import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from hcl_mcp.backends import DemoBackend, reap_device_processes
from hcl_mcp.comware import parse_ospf_peers
from hcl_mcp.device_task import perform
from hcl_mcp.errors import DomainError, UncertainWrite
from hcl_mcp.models import Device
from tests.conftest import execute

PEERS = """
 OSPF Process 1 with Router ID 10.255.255.1
         Area 0.0.0.0 interface 10.0.0.1(GigabitEthernet0/0)'s neighbors
 Router ID: 10.255.255.2    Address: 10.0.0.2
   State: Full  Mode: Nbr is Master  Priority: 1
"""


def test_peer_parser_is_separate_from_configuration():
    result = parse_ospf_peers(PEERS)
    assert result["recognized"]
    assert result["peers"] == [
        {
            "router_id": "10.255.255.2",
            "address": "10.0.0.2",
            "state": "Full",
            "process": 1,
            "area": 0,
        }
    ]
    assert not parse_ospf_peers("unrecognized output")["recognized"]
    assert parse_ospf_peers("OSPF Process 1 with Router ID 10.0.0.1")["peers"] == []


def test_demo_protocol_checks_are_not_inferred_from_config(service, intent):
    intent["protocol_checks"] = [
        {"device_id": "r1", "router_id": "10.255.255.2", "convergence_timeout": 0}
    ]
    job = execute(service, service.create_plan(intent))
    assert job["status"] == "partial"
    assert any(c["kind"] == "protocol" and c["status"] == "unknown" for c in job["checks"])
    assert job["saves"] == []


def test_protocol_full_adjacency_requires_readback(service, intent):
    class Neighbors(DemoBackend):
        def ospf_peers(self, lab, device):
            return parse_ospf_peers(PEERS)

    service.backend_factory = lambda lab: Neighbors(service.store)
    intent["protocol_checks"] = [{"device_id": "r1", "router_id": "10.255.255.2"}]
    job = execute(service, service.create_plan(intent))
    check = next(c for c in job["checks"] if c["kind"] == "protocol")
    assert check["status"] == "passed"
    assert check["evidence_ref"].startswith("ev-")


@pytest.fixture
def fake_connection(monkeypatch):
    class Connection:
        disconnected = False
        sent = []
        config = "#\nsysname R1\n#\ninterface GigabitEthernet0/0\n#\nreturn\n"

        def send_command(self, command, **kwargs):
            if command == "display version":
                return "H3C Comware Version 7.1.064"
            if command in ("display current-configuration", "display saved-configuration"):
                return self.config
            if command == "display ospf peer":
                return PEERS
            raise AssertionError(command)

        def send_config_set(self, commands, **kwargs):
            self.sent.extend(commands)
            return "compiled commands executed"

        def disconnect(self):
            self.disconnected = True

    connection = Connection()
    import netmiko

    monkeypatch.setattr(netmiko, "ConnectHandler", lambda **kwargs: connection)
    monkeypatch.setattr("hcl_mcp.device_task.assert_console_owner", lambda endpoint: None)
    return connection


def live_device():
    return Device(
        id="r1",
        name="R1",
        model="fixture-only",
        interfaces=["GigabitEthernet0/0"],
        endpoint={
            "transport": "telnet",
            "host": "127.0.0.1",
            "port": 2001,
            "console_pid": 12345,
            "expected_sysname": "R1",
            "expected_version": "Version 7.1.064",
        },
    )


def test_driver_route_query_is_read_only_and_identity_checked(fake_connection):
    original = fake_connection.send_command

    def command(value, **kwargs):
        if value == "display ip routing-table":
            return (
                "Destination/Mask Proto Pre Cost NextHop Interface\n"
                "10.20.0.0/24 OSPF 10 2 10.0.0.2 GE0/0\n"
            )
        return original(value, **kwargs)

    fake_connection.send_command = command
    result = perform({"device": live_device().model_dump(mode="json"), "action": "routing_table"})
    assert result["recognized"]
    assert result["routes"][0]["network"] == "10.20.0.0/24"
    assert result["routes"][0]["protocol"] == "OSPF"
    assert fake_connection.sent == []
    assert fake_connection.disconnected


def test_driver_snapshot_validates_identity_and_interfaces(fake_connection):
    request = {"device": live_device().model_dump(mode="json"), "action": "snapshot"}
    result = perform(request)
    assert result["identity"]["sysname"] == "R1"
    assert fake_connection.disconnected
    request["device"]["endpoint"]["expected_sysname"] = "WRONG"
    with pytest.raises(DomainError) as error:
        perform(request)
    assert error.value.code == "IDENTITY_MISMATCH"
    assert fake_connection.sent == []
    request["device"]["endpoint"]["expected_sysname"] = "R1"
    request["device"]["interfaces"] = ["GigabitEthernet9/9"]
    with pytest.raises(DomainError) as error:
        perform(request)
    assert error.value.code == "INTERFACE_MAPPING_UNVERIFIED"


def test_driver_failure_after_send_is_unknown(fake_connection, monkeypatch):
    def partial(*args, **kwargs):
        raise RuntimeError("Connection lost after applying the first command")

    monkeypatch.setattr(fake_connection, "send_config_set", partial)
    with pytest.raises(UncertainWrite):
        perform(
            {
                "device": live_device().model_dump(mode="json"),
                "action": "apply",
                "payload": {"commands": ["vlan 10", "quit"]},
            }
        )
    assert fake_connection.disconnected


def test_console_pid_change_blocks_before_connect(monkeypatch):
    import psutil

    from hcl_mcp.device_task import assert_console_owner

    monkeypatch.setattr(
        psutil,
        "net_connections",
        lambda **kwargs: [
            SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(port=2001), pid=54321)
        ],
    )
    with pytest.raises(DomainError) as error:
        assert_console_owner(live_device().endpoint)
    assert error.value.code == "CONSOLE_OWNER_MISMATCH"


def test_worker_restart_reaps_only_registered_runner(service):
    import psutil

    process = subprocess.Popen(
        [sys.executable, "-m", "hcl_mcp.device_task"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        root = service.settings.home / "runners"
        root.mkdir()
        record = root / "runner-test.json"
        record.write_text(
            json.dumps({"pid": process.pid, "created": psutil.Process(process.pid).create_time()})
        )
        reap_device_processes(service.settings)
        assert process.wait(timeout=3) is not None
        assert not record.exists()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
        process.stdin.close()


@pytest.mark.parametrize("iteration", range(10))
def test_ten_clean_simulated_runs(service, intent, iteration):
    plan = service.create_plan(intent)
    job = execute(service, plan, f"clean-run-{iteration}")
    assert job["status"] == "succeeded"
    assert all(check["status"] == "passed" for check in job["checks"])
