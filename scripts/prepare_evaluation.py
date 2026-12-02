"""Create a fixed, isolated demo dataset before read-only agent evaluation."""

import argparse
import time
from pathlib import Path

from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Lab
from hcl_mcp.projects import load_data
from hcl_mcp.service import TERMINAL, Service


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    args = parser.parse_args()
    examples = Path(__file__).resolve().parents[1] / "examples"
    settings = Settings(args.home.resolve(), (examples,))
    if (settings.home / "settings.json").exists():
        raise SystemExit("Use a fresh evaluation home; never reset an active lab implicitly")
    settings.initialize()
    service = Service(settings)
    try:
        data = load_data(examples / "demo.lab.yaml")
        data["id"] = "eval-lab"
        lab = Lab.model_validate(data)
        service.store.put("lab", lab.id, lab.model_dump(mode="json"), lab.id)
        intents = [
            {
                "lab_id": lab.id,
                "devices": [
                    {
                        "device_id": "sw1",
                        "vlans": [{"id": 10, "name": "users"}],
                        "ports": [
                            {"interface": "GigabitEthernet1/0/1", "mode": "access", "vlan": 10}
                        ],
                    }
                ],
            },
            {
                "lab_id": lab.id,
                "devices": [
                    {
                        "device_id": "r1",
                        "addresses": [{"interface": "GigabitEthernet0/0", "cidr": "10.10.10.1/24"}],
                        "ospf": {
                            "process": 1,
                            "router_id": "10.255.255.1",
                            "networks": [{"network": "10.10.10.0/24", "area": 0}],
                        },
                    }
                ],
                "protocol_checks": [
                    {"device_id": "r1", "router_id": "10.255.255.2", "convergence_timeout": 0}
                ],
            },
        ]
        for index, intent in enumerate(intents):
            plan = service.create_plan(intent)
            grant = service.grant(plan["id"])
            key = service.execute_plan(plan["id"], grant["id"], f"fixture-{index}", plan["digest"])[
                "job_id"
            ]
            deadline = time.monotonic() + 10
            while service.store.get("job", key)["status"] not in TERMINAL:
                if time.monotonic() >= deadline:
                    raise DomainError("FIXTURE_TIMEOUT", key)
                time.sleep(0.02)
            print(key, service.store.get("job", key)["status"])
    finally:
        service.close()
    print("Read-only evaluation dataset ready:", settings.home)


if __name__ == "__main__":
    main()
