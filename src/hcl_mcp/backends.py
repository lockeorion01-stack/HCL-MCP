from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

from hcl_mcp.comware import blank_state, render_config, set_value
from hcl_mcp.errors import DomainError, UncertainWrite
from hcl_mcp.storage import now, uid


class DemoBackend:
    """Persistent configuration simulator. It does not simulate packets/protocols."""

    def __init__(self, store):
        self.store = store

    def snapshot(self, lab, device):
        key = f"{lab.id}:{device.id}"
        try:
            state = self.store.get("demo_state", key)
        except DomainError as exc:
            if exc.code != "NOT_FOUND":
                raise
            state = {"running": blank_state(device.interfaces), "startup": None}
            self.store.put("demo_state", key, state, lab.id)
        return {
            "device_id": device.id,
            "execution_scope": "demo",
            "live_verified": False,
            "identity": {
                "device_id": device.id,
                "sysname": device.name,
                "model": device.model,
                "version": "simulator-0.1.0",
            },
            "state": state["running"],
            "config": render_config(device.name, state["running"]),
            "startup_state": state["startup"],
            "observed_at": now(),
        }

    def apply(self, lab, device, step):
        key = f"{lab.id}:{device.id}"
        state = self.store.get("demo_state", key)
        set_value(state["running"], step.kind, step.target, step.after)
        self.store.put("demo_state", key, state, lab.id, replace=True)
        return {"output": "Applied in configuration simulator; no network device was contacted"}

    def save(self, lab, device):
        key = f"{lab.id}:{device.id}"
        state = self.store.get("demo_state", key)
        state["startup"] = state["running"]
        self.store.put("demo_state", key, state, lab.id, replace=True)
        return {"output": "Simulated startup configuration saved"}

    def probe(self, lab, device, probe):
        return {
            "status": "unknown",
            "required": probe.required,
            "kind": "traffic",
            "reason": "Demo backend does not emulate packet forwarding",
            "live_verified": False,
        }

    def ospf_peers(self, lab, device):
        return {"recognized": False, "peers": [], "reason": "Demo does not simulate OSPF"}

    def routing_table(self, lab, device):
        return {"recognized": False, "routes": [], "reason": "Demo does not simulate routing"}


class LiveBackend:
    """Each action is isolated in a killable process. A timed-out write is unknown."""

    def __init__(self, settings):
        self.settings = settings

    def invoke(self, device, action, payload=None):
        if device.endpoint is None:
            raise DomainError(
                "DEVICE_UNBOUND", "Register a manifest with verified endpoint identity"
            )
        request = {
            "device": device.model_dump(mode="json"),
            "action": action,
            "payload": payload,
            "timeout": self.settings.device_timeout,
        }
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            import psutil
        except ImportError as exc:
            raise DomainError("LIVE_DEPENDENCY_MISSING", "Install the live extra") from exc
        root = self.settings.home / "runners"
        root.mkdir(exist_ok=True)
        record = root / f"{uid('runner')}.json"
        with tempfile.TemporaryFile() as output:
            process = subprocess.Popen(
                [sys.executable, "-m", "hcl_mcp.device_task"],
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                creationflags=flags,
            )
            try:
                record.write_text(
                    json.dumps(
                        {"pid": process.pid, "created": psutil.Process(process.pid).create_time()}
                    ),
                    encoding="utf-8",
                )
                process.communicate(json.dumps(request), timeout=self.settings.device_timeout + 10)
                output.seek(0)
                raw = output.read(4_000_001)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.communicate()
                if action in ("apply", "save"):
                    raise UncertainWrite() from exc
                raise DomainError("DEVICE_TIMEOUT", "Read action timed out") from exc
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                record.unlink(missing_ok=True)
        try:
            if len(raw) > 4_000_000:
                raise ValueError("Output limit exceeded")
            envelope = json.loads(raw)
        except (ValueError, TypeError) as exc:
            if action in ("apply", "save"):
                raise UncertainWrite("Device process ended without a valid write receipt") from exc
            raise DomainError(
                "DEVICE_PROCESS_ERROR", "Device driver did not return a receipt"
            ) from exc
        if not envelope.get("ok"):
            error = envelope.get("error", {})
            if error.get("code") == "WRITE_UNKNOWN" or (
                action in ("apply", "save")
                and error.get("code") in ("DEVICE_PROCESS_ERROR", "INTERNAL_ERROR")
            ):
                raise UncertainWrite()
            raise DomainError(
                error.get("code", "DEVICE_ERROR"), error.get("message", "Device action failed")
            )
        return envelope["result"]

    def snapshot(self, lab, device):
        return self.invoke(device, "snapshot")

    def apply(self, lab, device, step):
        return self.invoke(device, "apply", {"commands": step.commands})

    def save(self, lab, device):
        return self.invoke(device, "save")

    def probe(self, lab, device, probe):
        return self.invoke(device, "probe", probe.model_dump(mode="json"))

    def ospf_peers(self, lab, device):
        return self.invoke(device, "ospf_peers")

    def routing_table(self, lab, device):
        return self.invoke(device, "routing_table")


def reap_device_processes(settings):
    """A new Worker must terminate its predecessor's registered device runners."""
    root = settings.home / "runners"
    if not root.exists() or not list(root.glob("runner-*.json")):
        return
    import psutil

    for record in root.glob("runner-*.json"):
        data = json.loads(record.read_text(encoding="utf-8"))
        try:
            process = psutil.Process(data["pid"])
            if abs(process.create_time() - data["created"]) < 0.01:
                if "hcl_mcp.device_task" not in process.cmdline():
                    raise DomainError(
                        "RUNNER_IDENTITY_CONFLICT", "Runner PID is not our device process"
                    )
                process.kill()
                process.wait(timeout=10)
        except psutil.NoSuchProcess:
            pass
        record.unlink()
