"""Versioned, built-in scenarios and explicitly synthetic test observations."""

from __future__ import annotations

from copy import deepcopy

from hcl_mcp.errors import DomainError
from hcl_mcp.models import Identifier, Intent, Lab, Model
from hcl_mcp.storage import digest


class Scenario(Model):
    id: Identifier
    revision: str
    lab: Lab
    intent: Intent
    observations: dict[str, dict[str, str]]

    @property
    def content_digest(self):
        return digest(self.model_dump(mode="json"))


def get_scenario(scenario_id="ospf-pair", scenario_revision="1"):
    if (scenario_id, scenario_revision) != ("ospf-pair", "1"):
        raise DomainError(
            "SCENARIO_NOT_FOUND", "Only the versioned ospf-pair/1 scenario is available"
        )
    lab = Lab(
        id="scenario-ospf-pair",
        name="Two-router OSPF software contract test",
        devices=[
            {
                "id": key,
                "name": key.upper(),
                "model": "synthetic-comware-router",
                "interfaces": ["GigabitEthernet0/0", "LoopBack0"],
            }
            for key in ("r1", "r2")
        ],
        links=[
            {
                "a": {"device": "r1", "interface": "GigabitEthernet0/0"},
                "b": {"device": "r2", "interface": "GigabitEthernet0/0"},
            }
        ],
        allowed_test_networks=["10.255.0.0/30", "10.255.1.1/32", "10.255.2.2/32"],
    )
    devices, peers, routes, probes, observations = [], [], [], [], {}
    for local, remote in ((1, 2), (2, 1)):
        key = f"r{local}"
        devices.append(
            {
                "device_id": key,
                "addresses": [
                    {"interface": "GigabitEthernet0/0", "cidr": f"10.255.0.{local}/30"},
                    {"interface": "LoopBack0", "cidr": f"10.255.{local}.{local}/32"},
                ],
                "ospf": {
                    "process": 1,
                    "router_id": f"10.255.{local}.{local}",
                    "networks": [
                        {"network": "10.255.0.0/30"},
                        {"network": f"10.255.{local}.{local}/32"},
                    ],
                },
            }
        )
        peers.append(
            {"device_id": key, "router_id": f"10.255.{remote}.{remote}", "convergence_timeout": 0}
        )
        routes.append(
            {
                "device_id": key,
                "network": f"10.255.{remote}.{remote}/32",
                "next_hop": f"10.255.0.{remote}",
                "convergence_timeout": 0,
            }
        )
        probes.append(
            {
                "device_id": key,
                "source": f"10.255.{local}.{local}",
                "target": f"10.255.{remote}.{remote}",
            }
        )
        observations[key] = {
            "ospf": f"OSPF Process 1 with Router ID 10.255.{local}.{local}\n"
            f"Area 0.0.0.0 interface 10.255.0.{local}(GigabitEthernet0/0)'s neighbors\n"
            f"Router ID: 10.255.{remote}.{remote} Address: 10.255.0.{remote}\nState: Full\n",
            "routes": "Destination/Mask Proto Pre Cost NextHop Interface\n"
            f"10.255.{remote}.{remote}/32 OSPF 10 1 10.255.0.{remote} GE0/0\n",
            "ping": "Synthetic fixture: 5 packets transmitted, 5 received, 0% packet loss",
        }
    intent = Intent(
        lab_id=lab.id, devices=devices, protocol_checks=peers, route_checks=routes, probes=probes
    )
    return Scenario(
        id=scenario_id,
        revision=scenario_revision,
        lab=lab,
        intent=intent,
        observations=deepcopy(observations),
    )
