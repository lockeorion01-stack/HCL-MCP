from copy import deepcopy

import pytest
from pydantic import ValidationError

from hcl_mcp.backends import DemoBackend
from hcl_mcp.comware import parse_routing_table
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Plan
from hcl_mcp.planner import verify_seal
from hcl_mcp.storage import digest
from tests.conftest import execute

# Independently transcribed brief table layout from H3C Basic IP routing commands.
TABLE = """Routing Tables: Public
Destinations : 3 Routes : 4
Destination/Mask    Proto  Pre Cost NextHop       Interface
10.20.0.0/24        OSPF   10  2    10.10.10.2    GE0/0
                   OSPF   10  2    10.10.10.3    GE0/1
127.0.0.0/8        Direct  0  0    127.0.0.1     InLoop0
192.168.0.0/24     Static 60  0    10.10.10.2    GE0/0
<R1>
"""


def test_brief_route_table_and_continuation_rows():
    observation = parse_routing_table(TABLE)
    assert observation["recognized"]
    assert len(observation["routes"]) == 4
    assert observation["routes"][0] == {
        "network": "10.20.0.0/24",
        "protocol": "OSPF",
        "preference": 10,
        "cost": 2,
        "next_hop": "10.10.10.2",
        "interface": "GE0/0",
    }
    assert observation["routes"][1]["network"] == "10.20.0.0/24"
    assert observation["routes"][1]["next_hop"] == "10.10.10.3"


@pytest.mark.parametrize(
    "output",
    [
        "",
        "Unknown command",
        TABLE.replace("10.10.10.2", "999.1.1.1"),
        TABLE + "unrecognized row",
        TABLE.replace("Proto  Pre", "Protocol Preference"),
        TABLE.replace("OSPF   10  2", "OSPF   -1  2"),
    ],
)
def test_unrecognized_route_output_is_not_an_empty_success(output):
    assert parse_routing_table(output)["recognized"] is False


def test_legacy_golden_digest_still_verifies():
    # Captured using the pre-route-check canonical JSON contract; not calculated by seal().
    data = dict(
        schema_version="1.0",
        id="plan-" + "a" * 32,
        lab_id="legacy-lab",
        lab_hash="b" * 64,
        execution_scope="demo",
        created_at="2026-12-02T00:00:00+00:00",
        compiler_version="0.1.0",
        baseline={},
        steps=[],
        assertions=[],
        save=False,
        probes=[],
        protocol_checks=[],
        recovery_of=None,
        digest="4f621ee712c4e83d67fd64f11a524744eb6a500951a947f8e8e01abbb3e7fade",
    )
    verify_seal(Plan.model_validate(data))
    data["route_checks"] = [
        {"device_id": "r1", "network": "10.20.0.0/24", "next_hop": "10.10.10.2"}
    ]
    with pytest.raises(ValidationError):
        Plan.model_validate(data)


def test_recognized_empty_table_has_no_routes():
    result = parse_routing_table("Destination/Mask Proto Pre Cost NextHop Interface\n")
    assert result == {"recognized": True, "routes": []}


def test_legacy_plan_and_existing_authorization_remain_executable(service, intent):
    current = service.create_plan(intent)
    legacy = {key: value for key, value in current.items() if key not in ("route_checks", "digest")}
    legacy.update(schema_version="1.0", compiler_version="0.1.0")
    legacy["digest"] = digest(legacy)
    service.store.put("plan", legacy["id"], legacy, legacy["lab_id"], replace=True)
    assert execute(service, legacy)["status"] == "succeeded"


def route_intent(intent):
    result = deepcopy(intent)
    result["route_checks"] = [
        {
            "device_id": "r1",
            "network": "10.10.10.0/24",
            "next_hop": "10.10.10.2",
            "convergence_timeout": 0,
        }
    ]
    return result


def test_route_assertion_is_hashed_and_unknown_prevents_save(service, intent):
    plan = service.create_plan(route_intent(intent))
    assert (plan["schema_version"], plan["compiler_version"]) == ("1.1", "0.1.1")
    tampered = deepcopy(plan)
    tampered["route_checks"][0]["next_hop"] = "10.10.10.3"
    with pytest.raises(DomainError):
        verify_seal(Plan.model_validate(tampered))
    job = execute(service, plan)
    assert job["status"] == "partial"
    assert job["saves"] == []
    assert next(c for c in job["checks"] if c["kind"] == "routing")["status"] == "unknown"


@pytest.mark.parametrize(
    "protocol,hop,status",
    [
        ("OSPF", "10.10.10.2", "passed"),
        ("STATIC", "10.10.10.2", "failed"),
        ("OSPF", "10.10.10.3", "failed"),
    ],
)
def test_route_check_requires_protocol_prefix_and_next_hop(service, intent, protocol, hop, status):
    class Observed(DemoBackend):
        def routing_table(self, lab, device):
            return {
                "recognized": True,
                "routes": [{"network": "10.10.10.0/24", "protocol": protocol, "next_hop": hop}],
            }

    service.backend_factory = lambda lab: Observed(service.store)
    job = execute(service, service.create_plan(route_intent(intent)))
    check = next(c for c in job["checks"] if c["kind"] == "routing")
    assert check["status"] == status
    assert check["evidence_ref"].startswith("ev-")
    assert bool(job["saves"]) is (status == "passed")


@pytest.mark.parametrize(
    "field,value",
    [("network", "10.20.0.0/24"), ("next_hop", "192.168.1.1"), ("device_id", "missing")],
)
def test_route_checks_cannot_escape_registered_scope(service, intent, field, value):
    data = route_intent(intent)
    data["route_checks"][0][field] = value
    with pytest.raises(DomainError) as error:
        service.create_plan(data)
    assert error.value.code == "ROUTE_CHECK_SCOPE"
