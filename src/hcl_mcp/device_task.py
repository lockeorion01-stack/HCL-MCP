"""Private subprocess entry point; never registered as a public MCP tool."""

from __future__ import annotations

import json
import re
import sys
from ipaddress import IPv4Address

from hcl_mcp.comware import parse_config, parse_ospf_peers, parse_routing_table
from hcl_mcp.errors import DomainError, UncertainWrite
from hcl_mcp.models import Device, Probe
from hcl_mcp.storage import now


def assert_console_owner(endpoint):
    if endpoint.transport != "telnet":
        return
    import psutil

    try:
        matches = [
            c
            for c in psutil.net_connections(kind="tcp")
            if c.status == psutil.CONN_LISTEN and c.laddr.port == endpoint.port
        ]
    except psutil.AccessDenied as exc:
        raise DomainError("CONSOLE_OWNER_UNKNOWN", "Cannot verify Console listener owner") from exc
    if not matches or any(c.pid != endpoint.console_pid for c in matches):
        raise DomainError("CONSOLE_OWNER_MISMATCH", "Console listener PID changed")


def perform(request):
    try:
        from netmiko import ConnectHandler
    except ImportError as exc:
        raise DomainError("LIVE_DEPENDENCY_MISSING", "Install the live extra") from exc
    device = Device.model_validate(request["device"])
    endpoint = device.endpoint
    if endpoint is None:
        raise DomainError("DEVICE_UNBOUND", "Device endpoint missing")
    assert_console_owner(endpoint)
    username, password = "", ""
    if endpoint.credential_ref:
        import keyring

        raw = keyring.get_password("hcl-mcp", endpoint.credential_ref)
        if not raw:
            raise DomainError("CREDENTIAL_NOT_FOUND", "Create credential with the local CLI")
        credential = json.loads(raw)
        username, password = credential["username"], credential["password"]
    timeout = min(max(float(request.get("timeout", 45)), 5), 180)
    options = dict(
        device_type="hp_comware" + ("_telnet" if endpoint.transport == "telnet" else ""),
        host=str(endpoint.host),
        port=endpoint.port,
        username=username,
        password=password,
        conn_timeout=min(timeout, 15),
        auth_timeout=15,
        banner_timeout=15,
        timeout=timeout,
        read_timeout_override=timeout,
        fast_cli=False,
        session_log=None,
    )
    if endpoint.transport == "ssh":
        options.update(ssh_strict=True, system_host_keys=True)
    connection = None
    sent = False
    try:
        connection = ConnectHandler(**options)
        version = connection.send_command("display version", read_timeout=timeout)
        config = connection.send_command("display current-configuration", read_timeout=timeout)
        match = re.search(r"(?m)^\s*sysname\s+(\S+)\s*$", config)
        if (
            not match
            or match.group(1) != endpoint.expected_sysname
            or endpoint.expected_version not in version
        ):
            raise DomainError(
                "IDENTITY_MISMATCH", "Device identity does not match local registration"
            )
        action, payload = request["action"], request.get("payload") or {}
        observed = set(re.findall(r"(?m)^\s*interface\s+(\S+)\s*$", config))
        if not set(device.interfaces).issubset(observed):
            raise DomainError(
                "INTERFACE_MAPPING_UNVERIFIED", "Registered interface is absent from readback"
            )
        if action == "ospf_peers":
            output = connection.send_command("display ospf peer", read_timeout=timeout)
            return {**parse_ospf_peers(output), "output": output}
        if action == "routing_table":
            output = connection.send_command("display ip routing-table", read_timeout=timeout)
            return {**parse_routing_table(output), "output": output}
        if action == "snapshot":
            startup = connection.send_command("display saved-configuration", read_timeout=timeout)
            startup_known = bool(re.search(r"(?m)^\s*sysname\s+", startup))
            return {
                "device_id": device.id,
                "execution_scope": "live",
                "live_verified": True,
                "identity": {
                    "device_id": device.id,
                    "sysname": match.group(1),
                    "model": device.model,
                    "version": endpoint.expected_version,
                    "endpoint": f"{endpoint.host}:{endpoint.port}",
                },
                "state": parse_config(config, device.interfaces),
                "config": config,
                "startup_state": parse_config(startup, device.interfaces)
                if startup_known
                else None,
                "observed_at": now(),
            }
        if action == "apply":
            commands = payload["commands"]
            if not isinstance(commands, list) or not commands or len(commands) > 1024:
                raise DomainError("INVALID_COMMAND_BLOCK", "Invalid compiled command block")
            if any(not isinstance(c, str) or any(ch in c for ch in "\r\n;\x00") for c in commands):
                raise DomainError("INVALID_COMMAND_BLOCK", "Commands must be single lines")
            sent = True
            output = connection.send_config_set(
                commands,
                read_timeout=timeout,
                error_pattern=r"(?im)^\s*(?:%|Error:|Unrecognized command|Wrong parameter)",
            )
            return {"output": output}
        if action == "save":
            sent = True
            output = connection.send_command("save force", read_timeout=timeout)
            if not re.search(r"success|successfully", output, re.I):
                raise UncertainWrite("Save did not return an explicit success receipt")
            return {"output": output}
        if action == "probe":
            probe = Probe.model_validate(payload)
            source = f" -a {IPv4Address(probe.source)}" if probe.source else ""
            output = connection.send_command(
                f"ping -c {probe.count}{source} {IPv4Address(probe.target)}", read_timeout=timeout
            )
            match = re.search(r"(\d+(?:\.\d+)?)%\s+packet loss", output)
            status = (
                "unknown" if not match else ("passed" if float(match.group(1)) == 0 else "failed")
            )
            return {
                "kind": "traffic",
                "status": status,
                "required": probe.required,
                "output": output,
                "source_device": device.id,
                "target": str(probe.target),
                "live_verified": True,
            }
        raise DomainError("UNKNOWN_ACTION", action)
    except DomainError:
        raise
    except Exception as exc:
        if sent:
            raise UncertainWrite() from exc
        raise DomainError(
            "DEVICE_CONNECTION_ERROR", f"Driver failure: {type(exc).__name__}"
        ) from exc
    finally:
        if connection is not None:
            try:
                connection.disconnect()
            except Exception:
                # Failure to close cannot alter an already recorded action result.
                pass


def main():
    try:
        raw = sys.stdin.read(1_000_001)
        if len(raw) > 1_000_000:
            raise DomainError("REQUEST_TOO_LARGE", "Device request exceeds limit")
        result = perform(json.loads(raw))
        envelope = {"ok": True, "result": result}
    except DomainError as exc:
        envelope = {"ok": False, "error": exc.as_dict()}
    except Exception as exc:
        envelope = {
            "ok": False,
            "error": {"code": "DEVICE_PROCESS_ERROR", "message": type(exc).__name__},
        }
    sys.stdout.write(json.dumps(envelope))


if __name__ == "__main__":
    main()
