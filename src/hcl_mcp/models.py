from __future__ import annotations

from ipaddress import IPv4Address, IPv4Interface, IPv4Network
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]
Interface = Annotated[
    str, Field(pattern=r"^(?:[A-Za-z][A-Za-z-]*)(?:\d+)(?:[/\.]\d+)*$", max_length=80)
]
VlanId = Annotated[int, Field(ge=1, le=4094, strict=True)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True, allow_inf_nan=False)


class Endpoint(Model):
    transport: Literal["ssh", "telnet"]
    host: IPv4Address
    port: int = Field(ge=1, le=65535)
    credential_ref: Identifier | None = None
    expected_sysname: Identifier
    expected_version: str = Field(min_length=5, max_length=200)
    console_pid: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def lab_endpoint(self):
        octets = str(self.host)
        allowed = self.host.is_loopback or self.host in IPv4Network("10.0.0.0/8")
        allowed |= self.host in IPv4Network("172.16.0.0/12")
        allowed |= self.host in IPv4Network("192.168.0.0/16")
        if not allowed or self.host.is_multicast or self.host.is_unspecified:
            raise ValueError(f"Only explicitly registered local/private lab endpoints: {octets}")
        if self.transport == "telnet" and (not self.host.is_loopback or not self.console_pid):
            raise ValueError("Console Telnet requires loopback host and expected console_pid")
        if self.transport == "ssh" and not self.credential_ref:
            raise ValueError("SSH requires credential_ref")
        return self


class Device(Model):
    id: Identifier
    name: Identifier
    model: str = Field(min_length=1, max_length=100)
    interfaces: list[Interface] = Field(default_factory=list, max_length=256)
    endpoint: Endpoint | None = None

    @field_validator("interfaces")
    @classmethod
    def unique_interfaces(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Duplicate interface")
        return value


class LinkEnd(Model):
    device: Identifier
    interface: Interface


class Link(Model):
    a: LinkEnd
    b: LinkEnd


class Lab(Model):
    schema_version: Literal["1.0"] = "1.0"
    id: Identifier
    name: str = Field(min_length=1, max_length=120)
    backend: Literal["demo", "live"] = "demo"
    devices: list[Device] = Field(min_length=1, max_length=64)
    links: list[Link] = Field(default_factory=list, max_length=256)
    allowed_test_networks: list[IPv4Network] = Field(default_factory=list, max_length=64)
    source_ref: str | None = None
    source_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def validate_topology(self):
        by_id = {d.id: d for d in self.devices}
        if len(by_id) != len(self.devices) or len({d.name for d in self.devices}) != len(by_id):
            raise ValueError("Device IDs and names must be unique")
        used = set()
        for link in self.links:
            if link.a.device == link.b.device:
                raise ValueError("Self links are unsupported")
            for end in (link.a, link.b):
                if end.device not in by_id or end.interface not in by_id[end.device].interfaces:
                    raise ValueError("Link references an unknown device/interface")
                key = (end.device, end.interface)
                if key in used:
                    raise ValueError("Interface already connected")
                used.add(key)
        for network in self.allowed_test_networks:
            if not any(
                network.subnet_of(IPv4Network(n))
                for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8")
            ):
                raise ValueError("Test networks must be local/private lab subnets")
        endpoints = [(str(d.endpoint.host), d.endpoint.port) for d in self.devices if d.endpoint]
        if len(endpoints) != len(set(endpoints)):
            raise ValueError("Two devices cannot share one Console/SSH endpoint")
        if self.backend == "demo" and endpoints:
            raise ValueError("Demo devices cannot have network endpoints")
        return self


class Vlan(Model):
    id: VlanId
    name: Identifier | None = None


class Port(Model):
    interface: Interface
    mode: Literal["access", "trunk"]
    vlan: VlanId | None = None
    allowed_vlans: list[VlanId] = Field(default_factory=list, max_length=256)

    @model_validator(mode="after")
    def valid_mode(self):
        if self.mode == "access" and (self.vlan is None or self.allowed_vlans):
            raise ValueError("Access port needs vlan and no allowed_vlans")
        if self.mode == "trunk" and (self.vlan is not None or not self.allowed_vlans):
            raise ValueError("Trunk needs nonempty allowed_vlans and no access vlan")
        if len(set(self.allowed_vlans)) != len(self.allowed_vlans):
            raise ValueError("Duplicate allowed VLAN")
        return self


class Address(Model):
    interface: Interface
    cidr: IPv4Interface

    @field_validator("cidr")
    @classmethod
    def host_address(cls, value):
        if value.ip.is_multicast or value.ip.is_unspecified:
            raise ValueError("Invalid interface host address")
        if value.network.prefixlen < 31 and value.ip in (
            value.network.network_address,
            value.network.broadcast_address,
        ):
            raise ValueError("Network/broadcast address is not a host")
        return value


class Route(Model):
    network: IPv4Network
    next_hop: IPv4Address
    preference: int = Field(default=60, ge=1, le=255)


class OspfNetwork(Model):
    network: IPv4Network
    area: int = Field(default=0, ge=0, le=4294967295)


class Ospf(Model):
    process: int = Field(default=1, ge=1, le=65535)
    router_id: IPv4Address
    networks: list[OspfNetwork] = Field(min_length=1, max_length=128)


class DeviceIntent(Model):
    device_id: Identifier
    vlans: list[Vlan] = Field(default_factory=list, max_length=256)
    ports: list[Port] = Field(default_factory=list, max_length=128)
    addresses: list[Address] = Field(default_factory=list, max_length=128)
    routes: list[Route] = Field(default_factory=list, max_length=128)
    ospf: Ospf | None = None

    @model_validator(mode="after")
    def unique_targets(self):
        for values in (
            [v.id for v in self.vlans],
            [p.interface for p in self.ports],
            [a.interface for a in self.addresses],
            [str(r.network) for r in self.routes],
        ):
            if len(values) != len(set(values)):
                raise ValueError("Duplicate intent target")
        return self


class Probe(Model):
    device_id: Identifier
    target: IPv4Address
    source: IPv4Address | None = None
    count: int = Field(default=5, ge=1, le=10)
    required: bool = True


class OspfPeerCheck(Model):
    device_id: Identifier
    router_id: IPv4Address
    process: int = Field(default=1, ge=1, le=65535)
    area: int = Field(default=0, ge=0, le=4294967295)
    required: bool = True
    convergence_timeout: int = Field(default=30, ge=0, le=120)


class RouteCheck(Model):
    device_id: Identifier
    network: IPv4Network
    protocol: Literal["OSPF"] = "OSPF"
    next_hop: IPv4Address
    required: bool = True
    convergence_timeout: int = Field(default=30, ge=0, le=120)


class Intent(Model):
    lab_id: Identifier
    devices: list[DeviceIntent] = Field(min_length=1, max_length=64)
    save: bool = True
    probes: list[Probe] = Field(default_factory=list, max_length=32)
    protocol_checks: list[OspfPeerCheck] = Field(default_factory=list, max_length=16)
    route_checks: list[RouteCheck] = Field(default_factory=list, max_length=32)

    @model_validator(mode="after")
    def unique_devices(self):
        if len({d.device_id for d in self.devices}) != len(self.devices):
            raise ValueError("Duplicate device intent")
        addresses = [str(a.cidr.ip) for d in self.devices for a in d.addresses]
        if len(addresses) != len(set(addresses)):
            raise ValueError("Duplicate interface IP across devices")
        return self


class Step(Model):
    device_id: str
    kind: Literal["vlan", "port", "address", "route", "ospf"]
    target: str
    before: Any
    after: Any
    commands: list[str]
    inverse_commands: list[str]


class Plan(Model):
    schema_version: Literal["1.0", "1.1"] = "1.0"
    id: str
    lab_id: str
    lab_hash: str
    execution_scope: Literal["demo", "live"]
    created_at: str
    compiler_version: Literal["0.1.0", "0.1.1"] = "0.1.0"
    baseline: dict[str, str]
    steps: list[Step]
    assertions: list[dict[str, Any]]
    save: bool
    probes: list[Probe] = Field(default_factory=list)
    protocol_checks: list[OspfPeerCheck] = Field(default_factory=list)
    route_checks: list[RouteCheck] = Field(default_factory=list)
    recovery_of: str | None = None
    digest: str = ""

    @model_validator(mode="after")
    def compatible_digest_contract(self):
        expected = "0.1.0" if self.schema_version == "1.0" else "0.1.1"
        if self.compiler_version != expected or (
            self.schema_version == "1.0" and self.route_checks
        ):
            raise ValueError("Plan fields and compiler must match the versioned digest contract")
        return self
