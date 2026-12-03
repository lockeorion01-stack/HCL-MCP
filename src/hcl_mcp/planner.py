from __future__ import annotations

from hcl_mcp.comware import commands_for, snapshot_hash, value_at
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Intent, Lab, Plan, Step
from hcl_mcp.storage import digest, now, uid


def digest_payload(plan):
    excluded = {"digest"}
    if plan.schema_version == "1.0":
        excluded.add("route_checks")
    return plan.model_dump(mode="json", exclude=excluded)


def seal(plan):
    plan.digest = digest(digest_payload(plan))
    return plan


def verify_seal(plan):
    if digest(digest_payload(plan)) != plan.digest:
        raise DomainError("PLAN_CORRUPT", "Immutable plan digest mismatch")


def compile_plan(lab: Lab, intent: Intent, snapshots):
    if intent.lab_id != lab.id:
        raise DomainError("LAB_MISMATCH", "Intent and lab IDs differ")
    devices = {device.id: device for device in lab.devices}
    steps, assertions = [], []

    def change(device_id, kind, target, after):
        before = value_at(snapshots[device_id]["state"], kind, target)
        assertions.append({"device_id": device_id, "kind": kind, "target": target, "value": after})
        if before != after:
            steps.append(
                Step(
                    device_id=device_id,
                    kind=kind,
                    target=target,
                    before=before,
                    after=after,
                    commands=commands_for(kind, target, before, after),
                    inverse_commands=commands_for(kind, target, after, before),
                )
            )

    for wanted in intent.devices:
        device = devices.get(wanted.device_id)
        if device is None:
            raise DomainError("UNKNOWN_DEVICE", wanted.device_id)
        current = snapshots[wanted.device_id]["state"]
        vlans = set(current["vlans"]) | {str(v.id) for v in wanted.vlans}
        for vlan in sorted(wanted.vlans, key=lambda v: v.id):
            before = current["vlans"].get(str(vlan.id))
            change(
                device.id,
                "vlan",
                str(vlan.id),
                {"name": vlan.name if vlan.name is not None else (before or {}).get("name")},
            )
        for port in wanted.ports:
            needed = [port.vlan] if port.mode == "access" else port.allowed_vlans
            if not all(str(v) in vlans for v in needed):
                raise DomainError(
                    "MISSING_VLAN", "Create referenced VLANs in this or an earlier plan"
                )
            if port.interface not in device.interfaces:
                raise DomainError("UNKNOWN_INTERFACE", port.interface)
            change(
                device.id,
                "port",
                port.interface,
                {"mode": port.mode, "vlan": port.vlan, "allowed_vlans": sorted(port.allowed_vlans)},
            )
        for address in wanted.addresses:
            if address.interface not in device.interfaces:
                raise DomainError("UNKNOWN_INTERFACE", address.interface)
            change(device.id, "address", address.interface, str(address.cidr))
        for route in wanted.routes:
            change(
                device.id,
                "route",
                str(route.network),
                {"next_hop": str(route.next_hop), "preference": route.preference},
            )
        if wanted.ospf:
            value = {
                "router_id": str(wanted.ospf.router_id),
                "networks": sorted(
                    [n.model_dump(mode="json") for n in wanted.ospf.networks],
                    key=lambda n: (n["area"], n["network"]),
                ),
            }
            change(device.id, "ospf", str(wanted.ospf.process), value)
    touched = {d.device_id for d in intent.devices}
    if (
        not assertions
        and not intent.probes
        and not intent.protocol_checks
        and not intent.route_checks
    ):
        raise DomainError("EMPTY_INTENT", "Provide configuration goals or explicit checks")
    for check in intent.protocol_checks:
        if check.device_id not in touched:
            raise DomainError("PROTOCOL_SCOPE", "Protocol checks must reference an intended device")
    for check in intent.route_checks:
        if (
            check.device_id not in touched
            or not any(check.network.subnet_of(network) for network in lab.allowed_test_networks)
            or not any(check.next_hop in network for network in lab.allowed_test_networks)
        ):
            raise DomainError(
                "ROUTE_CHECK_SCOPE",
                "Route checks must stay within registered devices and test networks",
            )
    for probe in intent.probes:
        if probe.device_id not in touched:
            raise DomainError("PROBE_SCOPE", "Probe source must be an intended device")
        if not any(probe.target in n for n in lab.allowed_test_networks):
            raise DomainError("PROBE_SCOPE", "Probe destination outside registered lab subnets")
        if probe.source and not any(probe.source in n for n in lab.allowed_test_networks):
            raise DomainError("PROBE_SCOPE", "Probe source outside registered lab subnets")
    return seal(
        Plan(
            schema_version="1.1",
            compiler_version="0.1.1",
            id=uid("plan"),
            lab_id=lab.id,
            lab_hash=digest(lab.model_dump(mode="json")),
            execution_scope=lab.backend,
            created_at=now(),
            baseline={key: snapshot_hash(snapshots[key]) for key in sorted(touched)},
            steps=steps,
            assertions=assertions,
            save=intent.save,
            probes=intent.probes,
            protocol_checks=intent.protocol_checks,
            route_checks=intent.route_checks,
        )
    )


def check_baseline(plan, lab, snapshots):
    verify_seal(plan)
    if plan.lab_hash != digest(lab.model_dump(mode="json")):
        raise DomainError("PLAN_STALE", "Lab registration changed since planning")
    changed = [
        key for key, baseline in plan.baseline.items() if snapshot_hash(snapshots[key]) != baseline
    ]
    if changed:
        raise DomainError("PLAN_STALE", "Configuration or identity changed", devices=changed)


def recovery_plan(source: Plan, job, lab, snapshots):
    verify_seal(source)
    steps = []
    confirmed = {
        s["index"] for s in job["journal"] if s["status"] in ("confirmed", "unknown", "sent")
    }
    for index in reversed(range(len(source.steps))):
        if index not in confirmed:
            continue
        step = source.steps[index]
        actual = value_at(snapshots[step.device_id]["state"], step.kind, step.target)
        if actual == step.before:
            continue
        if actual != step.after:
            raise DomainError(
                "RECOVERY_CONFLICT",
                "Target differs from both pre/post change state",
                device_id=step.device_id,
                kind=step.kind,
                target=step.target,
            )
        steps.append(
            Step(
                device_id=step.device_id,
                kind=step.kind,
                target=step.target,
                before=step.after,
                after=step.before,
                commands=step.inverse_commands,
                inverse_commands=step.commands,
            )
        )
    # Even an already-restored target is asserted; recovery is not an unverified no-op.
    assertions = [
        {"device_id": s.device_id, "kind": s.kind, "target": s.target, "value": s.before}
        for i, s in enumerate(source.steps)
        if i in confirmed
    ]
    return seal(
        Plan(
            schema_version="1.1",
            compiler_version="0.1.1",
            id=uid("plan"),
            lab_id=lab.id,
            lab_hash=digest(lab.model_dump(mode="json")),
            execution_scope=lab.backend,
            created_at=now(),
            baseline={key: snapshot_hash(value) for key, value in snapshots.items()},
            steps=steps,
            assertions=assertions,
            save=source.save,
            recovery_of=job["id"],
        )
    )
