from __future__ import annotations

import importlib.util
import json
import os
import platform
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

from filelock import FileLock, Timeout

from hcl_mcp import __version__
from hcl_mcp.backends import DemoBackend, LiveBackend
from hcl_mcp.comware import value_at
from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError, UncertainWrite
from hcl_mcp.models import Intent, Lab, Plan
from hcl_mcp.planner import check_baseline, compile_plan, recovery_plan, verify_seal
from hcl_mcp.projects import discover, inspect_hcl
from hcl_mcp.storage import Evidence, Store, canonical, digest, now, uid

TERMINAL = {"succeeded", "failed", "partial", "cancelled", "needs_attention"}


class Service:
    def __init__(self, settings: Settings, *, backend_factory=None):
        self.settings = settings
        self.store = Store(settings.home)
        self.evidence = Evidence(self.store)
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="hcl-job")
        self.backend_factory = backend_factory
        from hcl_mcp.lab_runs import LabRuns

        self.lab_runs = LabRuns(self)

    def close(self):
        self.lab_runs.close()
        self.pool.shutdown(wait=True)

    def recover_interrupted(self):
        self.lab_runs.recover_interrupted()
        for job in self.store.all("job"):
            if job["status"] not in TERMINAL:
                for entry in job["journal"] + job["saves"]:
                    if entry["status"] == "sent":
                        entry["status"] = "unknown"
                self.store.patch(
                    "job",
                    job["id"],
                    {
                        "status": "needs_attention",
                        "journal": job["journal"],
                        "saves": job["saves"],
                        "error": {
                            "code": "WORKER_INTERRUPTED",
                            "message": "Reconcile before new writes",
                        },
                        "finished_at": now(),
                    },
                )

    def _load_lab(self, lab_id):
        lab = Lab.model_validate(self.store.get("lab", lab_id))
        actual = None
        if lab.source_ref:
            actual = inspect_hcl(self.settings, lab.source_ref)
            if actual["project_hash"] != lab.source_revision:
                raise DomainError(
                    "PROJECT_STALE", "HCL source files changed; re-register and replan"
                )
        return lab, actual

    def _lab(self, lab_id):
        return self._load_lab(lab_id)[0]

    def _backend(self, lab):
        if self.backend_factory:
            return self.backend_factory(lab)
        return DemoBackend(self.store) if lab.backend == "demo" else LiveBackend(self.settings)

    def _planned_lab(self, plan):
        lab = self._lab(plan.lab_id)
        if plan.lab_hash != digest(lab.model_dump(mode="json")):
            raise DomainError("PLAN_STALE", "Lab registration changed since planning")
        return lab

    def _lock(self, lab_id, timeout=0):
        return FileLock(
            str(self.settings.home / ("lab-" + digest(lab_id)[:24] + ".lock")), timeout=timeout
        )

    def _snapshots(self, lab, ids):
        devices = {d.id: d for d in lab.devices}
        unknown = set(ids) - devices.keys()
        if unknown:
            raise DomainError("UNKNOWN_DEVICE", "Unknown devices", devices=sorted(unknown))
        backend = self._backend(lab)
        return {key: backend.snapshot(lab, devices[key]) for key in sorted(ids)}

    def inspect_environment(self):
        return {
            "version": __version__,
            "python": platform.python_version(),
            "worker_pid": os.getpid(),
            "python_executable": sys.executable,
            "package_path": str(Path(__file__).resolve().parent),
            "os": platform.system(),
            "project_roots": [str(r) for r in self.settings.roots],
            "live_dependencies_installed": all(
                importlib.util.find_spec(m) is not None for m in ("netmiko", "keyring", "psutil")
            ),
            "hcl_runtime_verified": False,
            "transport": "stdio + authenticated local IPC",
        }

    def list_projects(self, limit=25, offset=0):
        registered = self.store.list("lab", limit=limit, offset=offset)
        # Discovery results are bounded, then paginated separately from registered labs.
        files = discover(self.settings)
        return {
            "registered": registered,
            "discovered": files[offset : offset + limit],
            "discovered_total": len(files),
            "discovered_next_offset": offset + limit if offset + limit < len(files) else None,
        }

    def get_topology(self, lab_id):
        lab, project = self._load_lab(lab_id)
        result = {
            "lab": lab.model_dump(mode="json"),
            "source": "registered_manifest",
            "runtime_verified": False,
        }
        if project:
            result.update(
                native_links=project["native_links"],
                native_devices=project["native_devices"],
                source="hcl_project_files",
            )
        return result

    def get_capabilities(self, lab_id):
        lab = self._lab(lab_id)
        return {
            "execution_scope": lab.backend,
            "configuration_templates": {
                k: "supported"
                for k in ("vlan", "access", "trunk", "ipv4", "static_route", "new_ospf")
            },
            "device_query": "supported" if lab.backend == "demo" else "unverified",
            "live_apply": "unverified" if lab.backend == "live" else "unsupported",
            "live_apply_gate": "local per-plan grant with --allow-live; never granted by MCP",
            "hcl_project_generation": "offline_native_net",
            "hcl_project_format": "hcl-net-3.0.1",
            "hcl_project_target_versions": ["3.0.1", "5.10.4"],
            "hcl_project_file_validation": "read_only_by_path",
            "hcl_gui_open": "unverified",
            "hcl_start_stop": "unverified",
            "lab_run_orchestration": "test_driver_only",
            "route_verification": "limited_active_route_parser",
            "packet_simulation": "unsupported" if lab.backend == "demo" else "not_applicable",
            "unbound_devices": [
                d.id for d in lab.devices if lab.backend == "live" and not d.endpoint
            ],
            "live_verified": False,
        }

    def inspect_device(self, lab_id, device_id):
        lab = self._lab(lab_id)
        try:
            with self._lock(lab_id):
                snapshot = self._snapshots(lab, [device_id])[device_id]
                ref = self.evidence.add(lab_id, "device_snapshot", snapshot)
        except Timeout as exc:
            raise DomainError("LAB_BUSY", "A lab task owns the device session") from exc
        return {key: value for key, value in snapshot.items() if key != "config"} | {
            "evidence_ref": ref
        }

    def create_plan(self, intent):
        intent = Intent.model_validate(intent)
        lab = self._lab(intent.lab_id)
        try:
            with self._lock(lab.id):
                snapshots = self._snapshots(lab, [d.device_id for d in intent.devices])
                plan = compile_plan(lab, intent, snapshots)
                if len(plan.steps) > 2048:
                    raise DomainError("PLAN_TOO_LARGE", "Split into plans of at most 2048 steps")
                self.store.put("plan", plan.id, plan.model_dump(mode="json"), lab.id)
        except Timeout as exc:
            raise DomainError("LAB_BUSY", "Wait for the active task before planning") from exc
        return plan.model_dump(mode="json")

    def get_plan(self, plan_id):
        plan = Plan.model_validate(self.store.get("plan", plan_id))
        verify_seal(plan)
        return plan.model_dump(mode="json")

    def validate_plan(self, plan_id):
        plan = Plan.model_validate(self.get_plan(plan_id))
        lab = self._planned_lab(plan)
        try:
            with self._lock(lab.id):
                check_baseline(plan, lab, self._snapshots(lab, plan.baseline))
        except Timeout as exc:
            raise DomainError("LAB_BUSY", "Wait for the active task") from exc
        return {
            "valid": True,
            "plan_id": plan.id,
            "digest": plan.digest,
            "execution_scope": lab.backend,
            "live_acceptance_passed": False,
        }

    def grant(self, plan_id, *, minutes=30, allow_live=False):
        """Trusted local CLI only. This method is deliberately absent from RPC/MCP."""
        if not 1 <= minutes <= 120:
            raise DomainError("INVALID_GRANT", "Grant lifetime must be 1..120 minutes")
        plan = Plan.model_validate(self.get_plan(plan_id))
        if plan.execution_scope == "live" and not allow_live:
            raise DomainError("LIVE_NOT_AUTHORIZED", "Local grant requires explicit --allow-live")
        key = uid("grant")
        result = {
            "id": key,
            "plan_hash": plan.digest,
            "lab_id": plan.lab_id,
            "expires_at": (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat(),
            "allow_live": allow_live,
            "used_by_job": None,
        }
        self.store.put("grant", key, result, plan.lab_id)
        return result

    def execute_plan(self, plan_id, grant_id, idempotency_key, plan_digest):
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 128:
            raise DomainError("INVALID_KEY", "idempotency_key must be 1..128 characters")
        plan = Plan.model_validate(self.get_plan(plan_id))
        if plan.digest != plan_digest:
            raise DomainError("PLAN_HASH_MISMATCH", "Provide the reviewed immutable plan digest")
        # Submission, grant consumption and deduplication are one durable transaction.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT plan_hash,job_id FROM submissions WHERE lab_id=? AND key=?",
                (plan.lab_id, idempotency_key),
            ).fetchone()
            if prior:
                if prior[0] != plan.digest:
                    raise DomainError(
                        "IDEMPOTENCY_CONFLICT", "Key already used for a different plan"
                    )
                return {"job_id": prior[1], "deduplicated": True}
            jobs = db.execute(
                "SELECT body FROM objects WHERE kind='job' AND lab_id=?", (plan.lab_id,)
            ).fetchall()
            if any(json.loads(row[0])["status"] not in TERMINAL for row in jobs):
                raise DomainError("LAB_BUSY", "Another job is queued/running for this lab")
            row = db.execute(
                "SELECT body FROM objects WHERE kind='grant' AND id=?", (grant_id,)
            ).fetchone()
            if row is None:
                raise DomainError("GRANT_REQUIRED", "Create a local CLI grant for this exact plan")
            grant = json.loads(row[0])
            self._validate_grant(grant, plan)
            key = uid("job")
            job = {
                "id": key,
                "lab_id": plan.lab_id,
                "plan_id": plan.id,
                "plan_hash": plan.digest,
                "grant_id": grant_id,
                "status": "queued",
                "execution_scope": plan.execution_scope,
                "live_acceptance_passed": False,
                "created_at": now(),
                "cancel_requested": False,
                "journal": [],
                "saves": [],
                "checks": [],
                "evidence_refs": [],
            }
            grant["used_by_job"] = key
            db.execute(
                "UPDATE objects SET body=? WHERE kind='grant' AND id=?",
                (canonical(grant), grant_id),
            )
            db.execute(
                "INSERT INTO objects VALUES (?,?,?,?,?)",
                ("job", key, plan.lab_id, canonical(job), now()),
            )
            db.execute(
                "INSERT INTO submissions VALUES (?,?,?,?)",
                (plan.lab_id, idempotency_key, plan.digest, key),
            )
        try:
            self.pool.submit(self._run_job, key)
        except RuntimeError as exc:
            self.store.patch("job", key, {"status": "failed", "error": {"code": "WORKER_STOPPING"}})
            raise DomainError("WORKER_STOPPING", "Task was not started") from exc
        return {"job_id": key, "deduplicated": False}

    @staticmethod
    def _validate_grant(grant, plan, job_id=None):
        if grant["plan_hash"] != plan.digest or grant["lab_id"] != plan.lab_id:
            raise DomainError("GRANT_SCOPE", "Grant is bound to a different plan")
        if datetime.fromisoformat(grant["expires_at"]) <= datetime.now(UTC):
            raise DomainError("GRANT_EXPIRED", "Local operation grant expired")
        if grant["used_by_job"] not in (None, job_id):
            raise DomainError("GRANT_USED", "Grant was already consumed")
        if plan.execution_scope == "live" and not grant["allow_live"]:
            raise DomainError("LIVE_NOT_AUTHORIZED", "Live configuration was not authorized")

    def _cancelled(self, key):
        if self.store.get("job", key)["cancel_requested"]:
            raise DomainError("CANCELLED", "Stopped at a command boundary; prior changes remain")

    def _record(self, key, field, item):
        job = self.store.get("job", key)
        values = job[field]
        values.append(item)
        self.store.patch("job", key, {field: values})

    def _update_receipt(self, key, field, index, status):
        values = self.store.get("job", key)[field]
        values[index]["status"] = status
        values[index]["updated_at"] = now()
        self.store.patch("job", key, {field: values})

    def _run_job(self, key):
        try:
            job = self.store.get("job", key)
            plan = Plan.model_validate(self.get_plan(job["plan_id"]))
            lab = self._planned_lab(plan)
            with self._lock(lab.id, timeout=2):
                self._validate_grant(self.store.get("grant", job["grant_id"]), plan, key)
                self._cancelled(key)
                snapshots = self._snapshots(lab, plan.baseline)
                check_baseline(plan, lab, snapshots)
                # An evidence write must succeed before any configuration is sent.
                ref = self.evidence.add(lab.id, "pre_change_backup", snapshots)
                self.store.patch("job", key, {"status": "running", "started_at": now()})
                self._record(key, "evidence_refs", ref)
                backend = self._backend(lab)
                devices = {d.id: d for d in lab.devices}
                for index, step in enumerate(plan.steps):
                    self._cancelled(key)
                    self._record(
                        key,
                        "journal",
                        {
                            "index": index,
                            "device_id": step.device_id,
                            "status": "sent",
                            "at": now(),
                        },
                    )
                    try:
                        receipt = backend.apply(lab, devices[step.device_id], step)
                    except UncertainWrite:
                        self._update_receipt(key, "journal", index, "unknown")
                        raise
                    except DomainError:
                        self._update_receipt(key, "journal", index, "failed")
                        raise
                    except Exception as exc:
                        self._update_receipt(key, "journal", index, "unknown")
                        raise UncertainWrite("Unexpected failure during a write") from exc
                    self._update_receipt(key, "journal", index, "confirmed")
                    self._record(
                        key, "evidence_refs", self.evidence.add(lab.id, "command_receipt", receipt)
                    )
                self._cancelled(key)
                snapshots = self._snapshots(lab, plan.baseline)
                checks = self._configuration_checks(plan, snapshots)
                self.store.patch("job", key, {"checks": checks})
                self._record(
                    key, "evidence_refs", self.evidence.add(lab.id, "runtime_readback", snapshots)
                )
                if any(c["status"] != "passed" for c in checks):
                    raise DomainError(
                        "VERIFICATION_FAILED", "Runtime configuration differs from plan"
                    )
                checks += self._protocol_checks(plan, lab, backend, devices, job_id=key)
                self.store.patch("job", key, {"checks": checks})
                for probe in plan.probes:
                    self._cancelled(key)
                    outcome = backend.probe(lab, devices[probe.device_id], probe)
                    ref = self.evidence.add(lab.id, "traffic_probe", outcome)
                    checks.append(
                        {k: v for k, v in outcome.items() if k != "output"} | {"evidence_ref": ref}
                    )
                self.store.patch("job", key, {"checks": checks})
                if any(c.get("required", True) and c["status"] != "passed" for c in checks):
                    raise DomainError(
                        "VERIFICATION_FAILED", "A required business check did not pass"
                    )
                if plan.save:
                    for index, device_id in enumerate(sorted(plan.baseline)):
                        self._cancelled(key)
                        self._record(
                            key, "saves", {"device_id": device_id, "status": "sent", "at": now()}
                        )
                        try:
                            receipt = backend.save(lab, devices[device_id])
                        except UncertainWrite:
                            self._update_receipt(key, "saves", index, "unknown")
                            raise
                        self._update_receipt(key, "saves", index, "confirmed")
                        self._record(
                            key, "evidence_refs", self.evidence.add(lab.id, "save_receipt", receipt)
                        )
                    final = self._snapshots(lab, plan.baseline)
                    checks += self._configuration_checks(plan, final, startup=True)
                    self.store.patch("job", key, {"checks": checks})
                    self._record(
                        key, "evidence_refs", self.evidence.add(lab.id, "startup_readback", final)
                    )
                self._cancelled(key)
                success = all(c["status"] == "passed" for c in checks if c.get("required", True))
                self.store.patch(
                    "job",
                    key,
                    {"status": "succeeded" if success else "partial", "finished_at": now()},
                )
        except Exception as exc:
            job = self.store.get("job", key)
            code = exc.code if isinstance(exc, DomainError) else "INTERNAL_ERROR"
            unknown = any(s["status"] in ("sent", "unknown") for s in job["journal"] + job["saves"])
            status = "needs_attention" if unknown else ("partial" if job["journal"] else "failed")
            if code == "CANCELLED":
                status = "cancelled"
            self.store.patch(
                "job",
                key,
                {
                    "status": status,
                    "finished_at": now(),
                    "error": exc.as_dict()
                    if isinstance(exc, DomainError)
                    else {"code": code, "message": type(exc).__name__},
                },
            )

    def _protocol_checks(self, plan, lab, backend, devices, job_id=None):
        checks = []
        for expected in plan.protocol_checks:
            deadline = time.monotonic() + expected.convergence_timeout
            attempts = 0
            while True:
                if job_id:
                    self._cancelled(job_id)
                observation = backend.ospf_peers(lab, devices[expected.device_id])
                attempts += 1
                matches = [
                    p
                    for p in observation["peers"]
                    if p["router_id"] == str(expected.router_id)
                    and p["process"] == expected.process
                    and p["area"] == expected.area
                ]
                status = (
                    "unknown"
                    if not observation["recognized"]
                    else (
                        "passed" if any(p["state"].lower() == "full" for p in matches) else "failed"
                    )
                )
                if status != "failed" or time.monotonic() >= deadline:
                    break
                time.sleep(min(0.25, max(0, deadline - time.monotonic())))
            ref = self.evidence.add(lab.id, "ospf_peer_observation", observation)
            checks.append(
                {
                    "kind": "protocol",
                    "protocol": "ospf",
                    "status": status,
                    "device_id": expected.device_id,
                    "target": str(expected.router_id),
                    "required": expected.required,
                    "attempts": attempts,
                    "evidence_ref": ref,
                }
            )
        for expected in plan.route_checks:
            deadline = time.monotonic() + expected.convergence_timeout
            attempts = 0
            while True:
                if job_id:
                    self._cancelled(job_id)
                observation = backend.routing_table(lab, devices[expected.device_id])
                attempts += 1
                matched = any(
                    row["network"] == str(expected.network)
                    and row["protocol"] == expected.protocol
                    and row["next_hop"] == str(expected.next_hop)
                    for row in observation["routes"]
                )
                status = (
                    "unknown"
                    if not observation["recognized"]
                    else ("passed" if matched else "failed")
                )
                if status != "failed" or time.monotonic() >= deadline:
                    break
                time.sleep(min(0.25, max(0, deadline - time.monotonic())))
            ref = self.evidence.add(lab.id, "routing_table_observation", observation)
            checks.append(
                {
                    "kind": "routing",
                    "protocol": expected.protocol,
                    "status": status,
                    "device_id": expected.device_id,
                    "target": str(expected.network),
                    "next_hop": str(expected.next_hop),
                    "required": expected.required,
                    "attempts": attempts,
                    "evidence_ref": ref,
                }
            )
        return checks

    @staticmethod
    def _configuration_checks(plan, snapshots, startup=False):
        results = []
        for item in plan.assertions:
            state = snapshots[item["device_id"]]["startup_state" if startup else "state"]
            actual = value_at(state, item["kind"], item["target"]) if state is not None else None
            results.append(
                {
                    "kind": "persistence" if startup else "runtime_config",
                    "device_id": item["device_id"],
                    "feature": item["kind"],
                    "target": item["target"],
                    "required": True,
                    "status": "unknown"
                    if state is None
                    else ("passed" if actual == item["value"] else "failed"),
                    "expected": item["value"],
                    "actual": actual,
                }
            )
        return results

    def list_jobs(self, lab_id=None, limit=25, offset=0):
        page = self.store.list("job", lab_id, limit, offset)
        page["items"] = [
            {k: v for k, v in j.items() if k not in ("journal", "checks", "evidence_refs")}
            for j in page["items"]
        ]
        return page

    def get_job(self, job_id, limit=25, offset=0):
        if not 1 <= limit <= 100 or offset < 0:
            raise DomainError("INVALID_PAGE", "Invalid job page")
        job = self.store.get("job", job_id)
        result = {k: v for k, v in job.items() if k not in ("journal", "checks", "evidence_refs")}
        for field in ("journal", "checks", "evidence_refs"):
            items = job[field]
            result[field] = {
                "items": items[offset : offset + limit],
                "total": len(items),
                "next_offset": offset + limit if offset + limit < len(items) else None,
            }
        return result

    def cancel_job(self, job_id):
        job = self.store.get("job", job_id)
        if job["status"] in TERMINAL:
            return {"job_id": job_id, "status": job["status"], "cancel_requested": False}
        self.store.patch("job", job_id, {"cancel_requested": True})
        return {
            "job_id": job_id,
            "status": "cancel_requested",
            "note": "Prior changes remain; consult final receipts",
        }

    def create_recovery_plan(self, job_id):
        job = self.store.get("job", job_id)
        if job["status"] not in TERMINAL:
            raise DomainError("JOB_ACTIVE", "Stop the job at a safe boundary before recovery")
        source = Plan.model_validate(self.get_plan(job["plan_id"]))
        lab = self._planned_lab(source)
        try:
            with self._lock(lab.id):
                snapshots = self._snapshots(lab, source.baseline)
                plan = recovery_plan(source, job, lab, snapshots)
                self.store.put("plan", plan.id, plan.model_dump(mode="json"), lab.id)
        except Timeout as exc:
            raise DomainError("LAB_BUSY", "Lab is busy") from exc
        return plan.model_dump(mode="json")

    def run_checks(self, plan_id):
        plan = Plan.model_validate(self.get_plan(plan_id))
        lab = self._planned_lab(plan)
        try:
            with self._lock(lab.id):
                snapshots = self._snapshots(lab, plan.baseline)
                checks = self._configuration_checks(plan, snapshots)
                if plan.save:
                    checks += self._configuration_checks(plan, snapshots, startup=True)
                backend = self._backend(lab)
                devices = {d.id: d for d in lab.devices}
                checks += self._protocol_checks(plan, lab, backend, devices)
                for probe in plan.probes:
                    outcome = backend.probe(lab, devices[probe.device_id], probe)
                    ref = self.evidence.add(lab.id, "traffic_probe", outcome)
                    checks.append(
                        {k: v for k, v in outcome.items() if k != "output"} | {"evidence_ref": ref}
                    )
                ref = self.evidence.add(
                    lab.id, "manual_checks", {"snapshots": snapshots, "checks": checks}
                )
        except Timeout as exc:
            raise DomainError("LAB_BUSY", "Lab is busy") from exc
        return {
            "checks": checks,
            "execution_scope": lab.backend,
            "evidence_ref": ref,
            "live_acceptance_passed": False,
        }

    def get_evidence(self, evidence_id, offset=0, limit=12000):
        return self.evidence.read(evidence_id, offset, limit)

    def export_report(self, job_id):
        job = self.store.get("job", job_id)
        plan = self.get_plan(job["plan_id"])
        root = self.settings.home / "reports"
        root.mkdir(exist_ok=True)
        summary = {
            "schema_version": "1.0",
            "generated_at": now(),
            "job": job,
            "plan": plan,
            "scope_notice": "Demo results do not verify HCL, protocols or traffic"
            if job["execution_scope"] == "demo"
            else "Only the listed checks were observed; no reboot acceptance implied",
        }
        json_path, md_path = root / f"{job_id}.json", root / f"{job_id}.md"
        json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        lines = [
            "# HCL MCP 实验报告",
            "",
            f"任务：{job_id}",
            f"状态：{job['status']}",
            f"执行范围：{job['execution_scope']}",
            "",
            summary["scope_notice"],
            "",
            "## 验收",
            "",
            "| 检查 | 设备 | 目标 | 结果 |",
            "|---|---|---|---|",
        ]
        for check in job["checks"]:
            lines.append(
                f"| {check['kind']} | {check.get('device_id', check.get('source_device', ''))} | "
                f"{check.get('target', '')} | {check['status']} |"
            )
        lines += ["", "## 证据引用", "", *[f"- {ref}" for ref in job["evidence_refs"]]]
        if job.get("error"):
            lines += ["", "## 错误", "", canonical(job["error"])]
        md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return {
            "markdown_path": str(md_path),
            "json_path": str(json_path),
            "status": job["status"],
            "execution_scope": job["execution_scope"],
        }

    def preview_lab_run(self, **params):
        return self.lab_runs.preview(params)

    def submit_lab_run(self, **params):
        return self.lab_runs.submit(params)

    def get_lab_run(self, run_id, limit=25, offset=0):
        return self.lab_runs.get(run_id, limit, offset)

    def cancel_lab_run(self, run_id):
        return self.lab_runs.cancel(run_id)

    def get_project_catalog(self, target_version="3.0.1"):
        from hcl_mcp.project_catalog import catalog

        return catalog(target_version)

    def validate_project_file(self, **params):
        from hcl_mcp.project_files import validate_file

        return validate_file(self.settings, params)

    def preview_project(self, **params):
        from hcl_mcp.project_builder import preview

        return preview(self.settings, params)

    def create_project(self, **params):
        from hcl_mcp.project_builder import generate

        return generate(self.settings, params)

    def dispatch(self, method, params):
        handlers = {
            "hcl_" + name: getattr(self, name)
            for name in (
                "inspect_environment",
                "list_projects",
                "get_topology",
                "get_capabilities",
                "inspect_device",
                "create_plan",
                "get_plan",
                "validate_plan",
                "execute_plan",
                "list_jobs",
                "get_job",
                "cancel_job",
                "create_recovery_plan",
                "run_checks",
                "get_evidence",
                "export_report",
                "preview_lab_run",
                "submit_lab_run",
                "get_lab_run",
                "cancel_lab_run",
                "get_project_catalog",
                "validate_project_file",
                "preview_project",
                "create_project",
            )
        }
        if method not in handlers:
            raise DomainError("UNKNOWN_METHOD", "Method is not exposed to MCP")
        return handlers[method](**params)
