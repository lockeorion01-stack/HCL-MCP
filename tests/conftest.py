import time

import pytest

from hcl_mcp.config import Settings
from hcl_mcp.models import Lab
from hcl_mcp.service import TERMINAL, Service


@pytest.fixture
def service(tmp_path):
    settings = Settings(tmp_path / "state", (tmp_path,))
    app = Service(settings)
    lab = Lab(
        id="test-lab",
        name="Test lab",
        devices=[
            {
                "id": "sw1",
                "name": "SW1",
                "model": "simulated-switch",
                "interfaces": ["GigabitEthernet1/0/1", "GigabitEthernet1/0/2"],
            },
            {
                "id": "r1",
                "name": "R1",
                "model": "simulated-router",
                "interfaces": ["GigabitEthernet0/0", "GigabitEthernet0/1"],
            },
        ],
        allowed_test_networks=["10.10.10.0/24"],
    )
    app.store.put("lab", lab.id, lab.model_dump(mode="json"), lab.id)
    yield app
    app.close()


@pytest.fixture
def intent():
    return {
        "lab_id": "test-lab",
        "devices": [
            {
                "device_id": "sw1",
                "vlans": [{"id": 10, "name": "users"}],
                "ports": [{"interface": "GigabitEthernet1/0/1", "mode": "access", "vlan": 10}],
            },
            {
                "device_id": "r1",
                "addresses": [{"interface": "GigabitEthernet0/0", "cidr": "10.10.10.1/24"}],
                "routes": [{"network": "10.20.20.0/24", "next_hop": "10.10.10.2"}],
                "ospf": {
                    "process": 1,
                    "router_id": "10.255.255.1",
                    "networks": [{"network": "10.10.10.0/24", "area": 0}],
                },
            },
        ],
    }


def wait_job(service, key):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        job = service.store.get("job", key)
        if job["status"] in TERMINAL:
            return job
        time.sleep(0.02)
    raise AssertionError("Test job did not finish")


def execute(service, plan, key="test-key"):
    grant = service.grant(plan["id"])
    submitted = service.execute_plan(plan["id"], grant["id"], key, plan["digest"])
    return wait_job(service, submitted["job_id"])
