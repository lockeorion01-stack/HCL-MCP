"""Deterministic subset of Comware configuration semantics; no shell execution."""

from __future__ import annotations

import re
from ipaddress import IPv4Address, IPv4Interface, IPv4Network

from hcl_mcp.errors import DomainError
from hcl_mcp.storage import digest


def normalize_config(text):
    lines = []
    for raw in text.replace("\r", "").splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip() in ("return", "display current-configuration"):
            continue
        if re.match(
            r"^(?:Current configuration|Building configuration|#\s*Last configuration)",
            line.strip(),
            re.I,
        ):
            continue
        lines.append(line)
    return "\n".join(lines)


def parse_ospf_peers(text):
    """Parse verbose Comware peers; unfamiliar output is never an empty success."""
    peers, process, area, pending = [], None, None, None
    recognized = False
    for line in text.splitlines():
        match = re.search(r"OSPF Process\s+(\d+)\b", line, re.I)
        if match:
            process, recognized = int(match.group(1)), True
        match = re.match(r"\s*Area\s+([\d.]+)\b", line)
        if match:
            raw = match.group(1)
            area = int(IPv4Address(raw)) if "." in raw else int(raw)
        match = re.match(r"\s*Router ID:\s*([\d.]+)\s+Address:\s*([\d.]+)", line)
        if match and process is not None and area is not None:
            pending = {
                "router_id": str(IPv4Address(match.group(1))),
                "address": str(IPv4Address(match.group(2))),
                "process": process,
                "area": area,
            }
        match = re.match(r"\s*State:\s*(\w+)", line)
        if match and pending is not None:
            peers.append(pending | {"state": match.group(1)})
            pending = None
    return {"recognized": recognized, "peers": peers}


def parse_routing_table(text):
    """Limited active-route brief format, including same-prefix continuation rows.

    Reference: H3C Basic IP routing commands, display ip routing-table.
    https://www.h3c.com/en/d_202207/1654955_294551_0.htm
    """
    routes, recognized, prefix = [], False, None
    for line in text.splitlines():
        fields = line.split()
        if fields == ["Destination/Mask", "Proto", "Pre", "Cost", "NextHop", "Interface"]:
            recognized = True
            continue
        if not recognized or not fields or re.fullmatch(r"[<\[].*[>\]]", line.strip()):
            continue
        try:
            if "/" in fields[0] and fields[0][0].isdigit():
                if len(fields) != 6:
                    raise ValueError("Unsupported route columns")
                prefix = str(IPv4Network(fields[0]))
                values = fields[1:]
            elif len(fields) == 5 and prefix is not None:
                values = fields
            else:
                raise ValueError("Unrecognized route row")
            protocol, preference, cost, hop, interface = values
            if not re.fullmatch(r"[A-Za-z][A-Za-z_/-]*", protocol) or not re.fullmatch(
                r"[\w./:-]{1,80}", interface
            ):
                raise ValueError("Invalid route fields")
            preference, cost = int(preference), int(cost)
            if preference < 0 or cost < 0 or len(routes) >= 8192:
                raise ValueError("Invalid or oversized route table")
            routes.append(
                {
                    "network": prefix,
                    "protocol": protocol.upper(),
                    "preference": preference,
                    "cost": cost,
                    "next_hop": str(IPv4Address(hop)),
                    "interface": interface,
                }
            )
        except (ValueError, IndexError):
            return {"recognized": False, "routes": [], "reason": "Unsupported route table output"}
    return {"recognized": recognized, "routes": routes}


def blank_state(interfaces):
    return {
        "vlans": {"1": {"name": None}},
        "ports": {i: {"mode": "access", "vlan": 1, "allowed_vlans": []} for i in interfaces},
        "addresses": {},
        "routes": {},
        "ospf": {},
    }


def parse_vlan_ranges(tokens):
    result, index = set(), 0
    if tokens == ["all"]:
        return list(range(1, 4095))
    while index < len(tokens):
        number = int(tokens[index])
        if index + 2 < len(tokens) and tokens[index + 1] == "to":
            end = int(tokens[index + 2])
            if not 1 <= number <= end <= 4094:
                raise ValueError("Invalid VLAN range")
            result.update(range(number, end + 1))
            index += 3
        else:
            if not 1 <= number <= 4094:
                raise ValueError("Invalid VLAN")
            result.add(number)
            index += 1
    return sorted(result)


def parse_config(text, interfaces):
    state = blank_state(interfaces)
    section, target, area = None, None, None
    for raw in text.replace("\r", "").splitlines():
        line = raw.strip()
        if line == "#":
            section, target, area = None, None, None
            continue
        parts = line.split()
        if not parts:
            continue
        try:
            if parts[0] == "vlan" and len(parts) == 2 and parts[1].isdigit():
                section, target = "vlan", parts[1]
                state["vlans"][target] = {"name": None}
            elif section == "vlan" and parts[0] == "name":
                state["vlans"][target]["name"] = " ".join(parts[1:])
            elif parts[0] == "interface" and len(parts) == 2:
                section, target = "interface", parts[1]
                if target in interfaces:
                    state["ports"][target] = {"mode": "access", "vlan": 1, "allowed_vlans": []}
            elif section == "interface" and target in interfaces:
                port = state["ports"][target]
                if parts[:2] == ["port", "link-type"]:
                    if parts[2] not in ("access", "trunk"):
                        raise DomainError("UNSUPPORTED_STATE", "Hybrid port is not supported")
                    port["mode"] = parts[2]
                    if parts[2] == "trunk":
                        port["vlan"], port["allowed_vlans"] = None, [1]
                elif parts[:3] == ["port", "access", "vlan"]:
                    port["vlan"] = int(parts[3])
                elif parts[:4] == ["port", "trunk", "permit", "vlan"]:
                    port["allowed_vlans"] = sorted(
                        set(port["allowed_vlans"]) | set(parse_vlan_ranges(parts[4:]))
                    )
                elif parts[:5] == ["undo", "port", "trunk", "permit", "vlan"]:
                    port["allowed_vlans"] = sorted(
                        set(port["allowed_vlans"]) - set(parse_vlan_ranges(parts[5:]))
                    )
                elif parts[:2] == ["ip", "address"]:
                    if len(parts) != 4 or target in state["addresses"]:
                        raise DomainError("UNSUPPORTED_STATE", "Multiple/secondary IPs unsupported")
                    state["addresses"][target] = str(IPv4Interface(f"{parts[2]}/{parts[3]}"))
            if parts[:2] == ["ip", "route-static"]:
                if len(parts) not in (5, 7) or (len(parts) == 7 and parts[5] != "preference"):
                    raise DomainError("UNSUPPORTED_STATE", "Unsupported static route syntax")
                network = str(IPv4Network(f"{parts[2]}/{parts[3]}", strict=True))
                if network in state["routes"]:
                    raise DomainError("UNSUPPORTED_STATE", "Multipath static routes unsupported")
                state["routes"][network] = {
                    "next_hop": str(IPv4Address(parts[4])),
                    "preference": int(parts[6]) if len(parts) == 7 else 60,
                }
            elif parts[0] == "ospf":
                if len(parts) != 4 or parts[2] != "router-id":
                    raise DomainError("UNSUPPORTED_STATE", "Explicit OSPF router-id required")
                section, target, area = "ospf", parts[1], None
                state["ospf"][target] = {"router_id": str(IPv4Address(parts[3])), "networks": []}
            elif section == "ospf" and parts[0] == "area":
                area = int(IPv4Address(parts[1])) if "." in parts[1] else int(parts[1])
            elif section == "ospf" and parts[0] == "network" and area is not None:
                wildcard = int(IPv4Address(parts[2]))
                mask = str(IPv4Address(wildcard ^ 0xFFFFFFFF))
                net = str(IPv4Network(f"{parts[1]}/{mask}", strict=True))
                state["ospf"][target]["networks"].append({"network": net, "area": area})
            elif section == "ospf" and line and not line.startswith(("#", "area", "network")):
                # Refuse modifying a process whose additional semantics are not represented.
                state["ospf"][target]["unmodeled"] = True
        except (IndexError, ValueError) as exc:
            raise DomainError(
                "PARSE_ERROR", "Unsupported configuration output", line=line[:120]
            ) from exc
    for process in state["ospf"].values():
        process["networks"].sort(key=lambda n: (n["area"], n["network"]))
    return state


STATE_KEYS = {
    "vlan": "vlans",
    "port": "ports",
    "address": "addresses",
    "route": "routes",
    "ospf": "ospf",
}


def value_at(state, kind, target):
    return state[STATE_KEYS[kind]].get(target)


def set_value(state, kind, target, value):
    if value is None:
        state[STATE_KEYS[kind]].pop(target, None)
    else:
        state[STATE_KEYS[kind]][target] = value


def snapshot_hash(snapshot):
    return digest(
        {"identity": snapshot["identity"], "config": normalize_config(snapshot["config"])}
    )


def interface_block(interface, lines):
    return [f"interface {interface}", *lines, "quit"]


def route_command(network, route, undo=False):
    n = IPv4Network(network)
    cmd = f"ip route-static {n.network_address} {n.netmask} {route['next_hop']}"
    if route["preference"] != 60:
        cmd += f" preference {route['preference']}"
    return [("undo " if undo else "") + cmd]


def commands_for(kind, target, old, new):
    if kind == "vlan":
        if new is None:
            if target == "1":
                raise DomainError("PROTECTED_RESOURCE", "Cannot delete VLAN 1")
            return [f"undo vlan {target}"]
        return [f"vlan {target}", "name " + new["name"] if new["name"] else "undo name", "quit"]
    if kind == "port":
        if new["mode"] == "access":
            lines = ["port link-type access", f"port access vlan {new['vlan']}"]
        else:
            vlans = " ".join(map(str, sorted(new["allowed_vlans"])))
            lines = [
                "port link-type trunk",
                "undo port trunk permit vlan all",
                "port trunk permit vlan " + vlans,
            ]
        return interface_block(target, lines)
    if kind == "address":
        lines = []
        if old:
            addr = IPv4Interface(old)
            lines.append(f"undo ip address {addr.ip} {addr.netmask}")
        if new:
            addr = IPv4Interface(new)
            lines.append(f"ip address {addr.ip} {addr.netmask}")
        return interface_block(target, lines)
    if kind == "route":
        return (route_command(target, old, True) if old else []) + (
            route_command(target, new) if new else []
        )
    if kind == "ospf":
        if new is None:
            return [f"undo ospf {target}"]
        if old is not None:
            raise DomainError(
                "UNSUPPORTED_MUTATION", "Existing OSPF process changes require manual review"
            )
        lines = [f"ospf {target} router-id {new['router_id']}"]
        for area in sorted({n["area"] for n in new["networks"]}):
            lines.append(f"area {area}")
            for item in new["networks"]:
                if item["area"] == area:
                    net = IPv4Network(item["network"])
                    lines.append(f"network {net.network_address} {net.hostmask}")
            lines.append("quit")
        return [*lines, "quit"]
    raise DomainError("UNSUPPORTED_FEATURE", kind)


def render_config(name, state):
    lines = ["#", f"sysname {name}", "#"]
    for key, value in sorted(state["vlans"].items(), key=lambda item: int(item[0])):
        lines += [f"vlan {key}"] + ([f" name {value['name']}"] if value["name"] else []) + ["#"]
    for key, port in sorted(state["ports"].items()):
        lines += [f"interface {key}", f" port link-type {port['mode']}"]
        if port["mode"] == "access":
            lines += [f" port access vlan {port['vlan']}"]
        else:
            lines += [
                " undo port trunk permit vlan all",
                " port trunk permit vlan " + " ".join(map(str, port["allowed_vlans"])),
            ]
        if key in state["addresses"]:
            ip = IPv4Interface(state["addresses"][key])
            lines.append(f" ip address {ip.ip} {ip.netmask}")
        lines.append("#")
    for key, value in sorted(state["routes"].items()):
        lines += route_command(key, value)
    lines.append("#")
    for key, value in sorted(state["ospf"].items()):
        lines += [cmd for cmd in commands_for("ospf", key, None, value) if cmd != "quit"] + ["#"]
    return "\n".join([*lines, "return", ""])
