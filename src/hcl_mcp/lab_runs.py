"""Durable, locally authorized software-test lab runs.

Real HCL lifecycle operations are deliberately gated until a driver has evidence.
"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from filelock import FileLock, Timeout

from hcl_mcp.errors import DomainError
from hcl_mcp.hcl_runtime import RuntimeProfile, TestRuntimeDriver, inspect_runtime, validate_profile
from hcl_mcp.lab_models import LabRunRecord, RunArgs, RunPage, RunPreview, RunSubmit
from hcl_mcp.lab_project import prepare_project
from hcl_mcp.lab_scenarios import get_scenario
from hcl_mcp.storage import canonical, digest, now, uid

TERMINAL = {"succeeded", "failed", "partial", "cancelled", "needs_attention"}
PHASES = [
    "preflight",
    "project",
    "open",
    "start",
    "bind",
    "plan",
    "configure_verify_save",
    "cold_reopen",
    "verify_reopened",
    "cleanup",
    "report",
]


class LabRuns:
    def __init__(self, service):
        self.service, self.store, self.settings = service, service.store, service.settings
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="hcl-lab-run")
        self.driver_factory = TestRuntimeDriver
        with self.store.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS lab_run_submissions (
                    profile_id TEXT NOT NULL, request_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL, run_id TEXT NOT NULL,
                    PRIMARY KEY(profile_id, request_key));
                CREATE TABLE IF NOT EXISTS lab_runtime_reservations (
                    profile_id TEXT PRIMARY KEY, run_id TEXT NOT NULL UNIQUE);
            """)

    def close(self):
        self.pool.shutdown(wait=True)

    def register_profile(self, data):
        """Trusted local CLI only; never registered as RPC/MCP."""
        profile = validate_profile(self.settings, RuntimeProfile.model_validate(data))
        lock = self.settings.home / ("runtime-" + digest(profile.id)[:24] + ".lock")
        try:
            with FileLock(str(lock), timeout=0), self.store.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute(
                    "SELECT 1 FROM lab_runtime_reservations WHERE profile_id=?", (profile.id,)
                ).fetchone():
                    raise DomainError(
                        "RUNTIME_BUSY", "Release the existing run before changing its profile"
                    )
                db.execute(
                    "INSERT OR REPLACE INTO objects VALUES (?,?,?,?,?)",
                    (
                        "runtime_profile",
                        profile.id,
                        None,
                        canonical(profile.model_dump(mode="json")),
                        now(),
                    ),
                )
        except Timeout as exc:
            raise DomainError("RUNTIME_BUSY", "Runtime profile is in use") from exc
        return {**profile.model_dump(mode="json"), "profile_digest": profile.content_digest}

    def profile(self, profile_id):
        return validate_profile(
            self.settings,
            RuntimeProfile.model_validate(self.store.get("runtime_profile", profile_id)),
        )

    def inspect(self, profile_id=None):
        return inspect_runtime(self.profile(profile_id) if profile_id else None)

    def preview(self, data):
        request = RunPreview.model_validate(data)
        profile = self.profile(request.profile_id)
        scenario = get_scenario(request.scenario_id, request.scenario_revision)
        observation = inspect_runtime(profile)
        payload = {
            **request.model_dump(mode="json"),
            "scenario_digest": scenario.content_digest,
            "profile_digest": profile.content_digest,
        }
        return {
            **payload,
            "request_digest": digest(payload),
            "ready": observation["ready"],
            "execution_scope": observation["execution_scope"],
            "hcl_runtime_verified": False,
            "gaps": observation["gaps"],
            "phases": PHASES,
            "required_checks": [
                "runtime_config",
                "ospf_full",
                "ospf_route",
                "bidirectional_ping",
                "saved_config",
                "cold_reopen_checks",
            ],
            "test_observations_only": profile.driver == "test",
            "scenario": scenario.model_dump(mode="json", exclude={"observations"}),
        }

    def authorize(self, data, *, minutes=30, max_runs=1, allow_test_driver=False):
        """Bounded local authorization, absent from public dispatch."""
        if not 1 <= minutes <= 1440 or not 1 <= max_runs <= 100:
            raise DomainError(
                "INVALID_POLICY", "Policy requires 1..1440 minutes and 1..100 attempts"
            )
        preview = self.preview(data)
        if not preview["ready"]:
            raise DomainError(
                "LIFECYCLE_UNVERIFIED", "Native HCL lifecycle cannot be authorized yet"
            )
        if not allow_test_driver:
            raise DomainError(
                "TEST_DRIVER_AUTH_REQUIRED", "Explicitly allow the software-only test driver"
            )
        policy = {
            "id": uid("policy"),
            "request_digest": preview["request_digest"],
            "profile_id": preview["profile_id"],
            "created_at": now(),
            "expires_at": (datetime.now(UTC) + timedelta(minutes=minutes)).isoformat(),
            "max_runs": max_runs,
            "used_runs": 0,
            "revoked": False,
            "execution_scope": "test",
            "hcl_runtime_verified": False,
        }
        self.store.put("run_policy", policy["id"], policy)
        return policy

    def revoke(self, policy_id):
        return self.store.patch("run_policy", policy_id, {"revoked": True})

    @staticmethod
    def _validate_policy(policy, request_digest, *, consume=False):
        if policy["revoked"] or datetime.fromisoformat(policy["expires_at"]) <= datetime.now(UTC):
            raise DomainError("POLICY_EXPIRED", "Scenario policy expired or was revoked")
        if policy["request_digest"] != request_digest or policy["execution_scope"] != "test":
            raise DomainError("POLICY_SCOPE", "Policy does not authorize this exact test request")
        if consume and policy["used_runs"] >= policy["max_runs"]:
            raise DomainError("POLICY_EXHAUSTED", "Scenario policy has no attempts left")

    def _prior(self, db, request):
        prior = db.execute(
            "SELECT request_digest,run_id FROM lab_run_submissions WHERE profile_id=? AND request_key=?",
            (request.profile_id, request.idempotency_key),
        ).fetchone()
        if prior:
            run = self.store.get("lab_run", prior[1])
            same = all(
                run["request"][key] == getattr(request, key) for key in RunPreview.model_fields
            )
            if prior[0] != request.request_digest or not same:
                raise DomainError(
                    "IDEMPOTENCY_CONFLICT", "Key already identifies a different lab request"
                )
            return {"run_id": prior[1], "deduplicated": True}
        return None

    def submit(self, data):
        request = RunSubmit.model_validate(data)
        with self.store.connection() as db:
            prior = self._prior(db, request)
            if prior:
                return prior
        raw = request.model_dump(mode="json", include=set(RunPreview.model_fields))
        preview = self.preview(raw)
        if not preview["ready"]:
            raise DomainError(
                "LIFECYCLE_UNVERIFIED", "Native HCL lifecycle operations are unavailable"
            )
        if request.request_digest != preview["request_digest"]:
            raise DomainError("REQUEST_STALE", "Review the current scenario and profile again")
        profile = self.profile(request.profile_id)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = self._prior(db, request)
            if prior:
                return prior
            row = db.execute(
                "SELECT body FROM objects WHERE kind='run_policy' AND id=?", (request.policy_id,)
            ).fetchone()
            if row is None:
                raise DomainError(
                    "POLICY_REQUIRED", "Authorize this exact scenario from the local CLI"
                )
            policy = json.loads(row[0])
            self._validate_policy(policy, request.request_digest, consume=True)
            if db.execute(
                "SELECT 1 FROM lab_runtime_reservations WHERE profile_id=?", (profile.id,)
            ).fetchone():
                raise DomainError(
                    "RUNTIME_BUSY", "Another run owns this runtime, including retained resources"
                )
            run_id = uid("run")
            run = {
                "id": run_id,
                "request": raw,
                "request_digest": request.request_digest,
                "profile_snapshot": profile.model_dump(mode="json"),
                "policy_id": policy["id"],
                "scenario_digest": preview["scenario_digest"],
                "profile_digest": preview["profile_digest"],
                "created_at": now(),
                "status": "queued",
                "phase": "queued",
                "cancel_requested": False,
                "execution_scope": "test",
                "test_observations_only": True,
                "hcl_runtime_verified": False,
                "live_acceptance_passed": False,
                "actions": [],
                "checks": [],
                "failure_cleanup": "retain_for_review",
            }
            policy["used_runs"] += 1
            run = LabRunRecord.model_validate(run).model_dump(mode="json", exclude_none=True)
            db.execute(
                "UPDATE objects SET body=? WHERE kind='run_policy' AND id=?",
                (canonical(policy), policy["id"]),
            )
            db.execute(
                "INSERT INTO objects VALUES (?,?,?,?,?)",
                ("lab_run", run_id, None, canonical(run), now()),
            )
            db.execute(
                "INSERT INTO lab_run_submissions VALUES (?,?,?,?)",
                (profile.id, request.idempotency_key, request.request_digest, run_id),
            )
            db.execute("INSERT INTO lab_runtime_reservations VALUES (?,?)", (profile.id, run_id))
        try:
            self.pool.submit(self._run, run_id)
        except RuntimeError as exc:
            self.store.patch(
                "lab_run",
                run_id,
                {"status": "failed", "error": {"code": "WORKER_STOPPING"}, "finished_at": now()},
            )
            self._unreserve(run)
            raise DomainError("WORKER_STOPPING", "Lab run was not started") from exc
        return {"run_id": run_id, "deduplicated": False}

    def get(self, run_id, limit=25, offset=0):
        page = RunPage(run_id=run_id, limit=limit, offset=offset)
        run = LabRunRecord.model_validate(self.store.get("lab_run", page.run_id)).model_dump(
            mode="json", exclude_none=True
        )
        result = {key: value for key, value in run.items() if key not in ("actions", "checks")}
        for key in ("actions", "checks"):
            values = run[key]
            result[key] = values[offset : offset + limit]
            result[key + "_total"] = len(values)
            result[key + "_next_offset"] = offset + limit if offset + limit < len(values) else None
        return result

    def cancel(self, run_id):
        RunArgs(run_id=run_id)
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT body FROM objects WHERE kind='lab_run' AND id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise DomainError("NOT_FOUND", "Unknown run")
            run = json.loads(row[0])
            if run["status"] in TERMINAL:
                return {"run_id": run_id, "status": run["status"]}
            run["cancel_requested"] = True
            db.execute(
                "UPDATE objects SET body=? WHERE kind='lab_run' AND id=?", (canonical(run), run_id)
            )
        return {"run_id": run_id, "status": "cancel_requested"}

    def _check(self, run_id):
        run = self.store.get("lab_run", run_id)
        if run["status"] in TERMINAL:
            raise DomainError("RUN_NOT_ACTIVE", "Terminal runs cannot issue new actions")
        if run["cancel_requested"]:
            raise DomainError("CANCELLED", "Run cancelled at an action boundary")
        self._validate_policy(self.store.get("run_policy", run["policy_id"]), run["request_digest"])
        if (datetime.now(UTC) - datetime.fromisoformat(run["created_at"])).total_seconds() > 300:
            raise DomainError("RUN_TIMEOUT", "Software run exceeded its 300 second budget")
        return run

    def _phase(self, run_id, name, action, *, write=False):
        run = self._check(run_id)
        actions = run["actions"]
        index = len(actions)
        actions.append({"phase": name, "write": write, "status": "prepared", "at": now()})
        self.store.patch("lab_run", run_id, {"phase": name, "actions": actions})
        # Linearize cancellation/policy checks and the sent boundary in SQLite.
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            latest = json.loads(
                db.execute(
                    "SELECT body FROM objects WHERE kind='lab_run' AND id=?", (run_id,)
                ).fetchone()[0]
            )
            if latest["cancel_requested"] or latest["status"] in TERMINAL:
                raise DomainError("CANCELLED", "Action was cancelled before dispatch")
            policy = json.loads(
                db.execute(
                    "SELECT body FROM objects WHERE kind='run_policy' AND id=?",
                    (latest["policy_id"],),
                ).fetchone()[0]
            )
            self._validate_policy(policy, latest["request_digest"])
            if (
                datetime.now(UTC) - datetime.fromisoformat(latest["created_at"])
            ).total_seconds() > 300:
                raise DomainError("RUN_TIMEOUT", "Software run exceeded its 300 second budget")
            actions = latest["actions"]
            actions[index]["status"] = "sent"
            latest["actions"] = actions
            db.execute(
                "UPDATE objects SET body=? WHERE kind='lab_run' AND id=?",
                (canonical(latest), run_id),
            )
        try:
            value = action()
            evidence_ref = self.service.evidence.add(
                run_id, "lab_run_" + name, {"execution_scope": "test", "result": value}
            )
        except Exception:
            actions[index]["status"] = "unknown" if write else "failed"
            self.store.patch("lab_run", run_id, {"actions": actions})
            raise
        actions[index].update(
            status="confirmed",
            confirmed_at=now(),
            evidence_ref=evidence_ref,
            receipt_digest=digest(value),
        )
        self.store.patch("lab_run", run_id, {"actions": actions})
        return value

    def _unreserve(self, run):
        with self.store.connection() as db:
            db.execute(
                "DELETE FROM lab_runtime_reservations WHERE profile_id=? AND run_id=?",
                (run["request"]["profile_id"], run["id"]),
            )

    def _execute(self, run_id, child, plan):
        self._check(run_id)
        if plan["execution_scope"] != "demo":
            raise DomainError(
                "LIFECYCLE_UNVERIFIED", "Automatic execution permits only the explicit test driver"
            )
        grant = child.grant(plan["id"])
        self.store.patch("lab_run", run_id, {"plan_id": plan["id"], "plan_digest": plan["digest"]})
        submitted = child.execute_plan(plan["id"], grant["id"], run_id, plan["digest"])
        self.store.patch("lab_run", run_id, {"child_job_id": submitted["job_id"]})
        boundary_error = None
        while True:
            job = self.store.get("job", submitted["job_id"])
            if job["status"] in TERMINAL:
                break
            try:
                self._check(run_id)
            except DomainError as exc:
                boundary_error = exc
                child.cancel_job(job["id"])
            time.sleep(0.03)
        self.store.patch(
            "lab_run",
            run_id,
            {"checks": [{**check, "phase": "initial"} for check in job["checks"]]},
        )
        if boundary_error:
            job["run_boundary_error"] = boundary_error.as_dict()
        return job

    def _write_report(self, run_id):
        run = self.store.get("lab_run", run_id)
        root = self.settings.home / "reports"
        root.mkdir(exist_ok=True)
        data = {
            "run_id": run_id,
            "execution_scope": "test",
            "hcl_runtime_verified": False,
            "test_observations_only": True,
            "generated_at": now(),
            "task_status_authority": "hcl_get_lab_run",
            "checks": run["checks"],
            "actions": [item for item in run["actions"] if item["phase"] != "report"],
            "error": run.get("error"),
            "child_job_id": run.get("child_job_id"),
            "scenario_id": run["request"]["scenario_id"],
            "scenario_revision": run["request"]["scenario_revision"],
            "profile_id": run["request"]["profile_id"],
            "retention": run["request"]["retention"],
            "request_digest": run["request_digest"],
            "runtime_state": self.store.get("runtime_state", run_id)
            if self._has_state(run_id)
            else None,
        }
        paths = {
            "json_path": str(root / f"{run_id}.json"),
            "markdown_path": str(root / f"{run_id}.md"),
        }
        from pathlib import Path

        markdown = f"# Software-only lab run {run_id}\n\nSynthetic observations; not real HCL acceptance.\n\n"
        markdown += "Use the run status API for authoritative task completion.\n\n"
        markdown += "| Phase | Check | Status |\n|---|---|---|\n"
        markdown += "".join(
            f"| {check['phase']} | {check['kind']} | {check['status']} |\n"
            for check in run["checks"]
        )
        for key, content in (
            ("json_path", json.dumps(data, ensure_ascii=False, indent=2)),
            ("markdown_path", markdown),
        ):
            target = Path(paths[key])
            temporary = target.with_suffix(target.suffix + ".tmp")
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(target)
        return paths

    def _run(self, run_id):
        child = None
        try:
            run = self._check(run_id)
            profile = self.profile(run["request"]["profile_id"])
            preview = self.preview(run["request"])
            if preview["request_digest"] != run["request_digest"] or not preview["ready"]:
                raise DomainError("REQUEST_STALE", "Scenario or runtime changed before execution")
            scenario = get_scenario(
                run["request"]["scenario_id"], run["request"]["scenario_revision"]
            )
            driver = self.driver_factory(self.store, run_id, profile, scenario)
            self.store.patch("lab_run", run_id, {"status": "running", "started_at": now()})
            self._phase(run_id, "preflight", lambda: inspect_runtime(profile))
            project = self._phase(
                run_id,
                "project",
                lambda: prepare_project(self.settings, profile, run_id, scenario),
                write=True,
            )
            self.store.patch("lab_run", run_id, {"project": project})
            self._phase(run_id, "open", lambda: driver.open_project(project), write=True)
            self._phase(run_id, "start", driver.start_devices, write=True)
            lab = scenario.lab.model_copy(update={"id": "lab-" + run_id[4:]})
            self._phase(
                run_id,
                "bind",
                lambda: self.store.put("lab", lab.id, lab.model_dump(mode="json"), lab.id),
            )
            self.store.patch("lab_run", run_id, {"lab_id": lab.id})
            from hcl_mcp.service import Service

            child = Service(self.settings, backend_factory=lambda unused: driver.backend())
            intent = scenario.intent.model_copy(update={"lab_id": lab.id})
            plan = self._phase(
                run_id, "plan", lambda: child.create_plan(intent.model_dump(mode="json"))
            )
            job = self._phase(
                run_id,
                "configure_verify_save",
                lambda: self._execute(run_id, child, plan),
                write=True,
            )
            if job.get("run_boundary_error"):
                error = job["run_boundary_error"]
                raise DomainError(error["code"], error["message"])
            if job["status"] != "succeeded":
                raise DomainError(
                    "CHILD_JOB_FAILED",
                    "Configuration job did not pass",
                    job_id=job["id"],
                    child_status=job["status"],
                )
            self._phase(run_id, "cold_reopen", lambda: driver.cold_reopen(lab, project), write=True)
            checks = self._phase(run_id, "verify_reopened", lambda: child.run_checks(plan["id"]))[
                "checks"
            ]
            self.store.patch(
                "lab_run",
                run_id,
                {
                    "checks": self.store.get("lab_run", run_id)["checks"]
                    + [{**check, "phase": "reopened"} for check in checks]
                },
            )
            if any(check.get("required", True) and check["status"] != "passed" for check in checks):
                raise DomainError(
                    "REOPEN_VERIFICATION_FAILED", "A required cold-reopen check did not pass"
                )
            if run["request"]["retention"] == "stop":
                self._phase(run_id, "cleanup", driver.stop_devices, write=True)
                if driver.observe()["running"]:
                    raise DomainError("CLEANUP_UNCONFIRMED", "Test driver did not stop")
                self._unreserve(run)
            else:
                self._phase(run_id, "cleanup", driver.observe)
            paths = self._phase(run_id, "report", lambda: self._write_report(run_id))
            self._complete(run_id, paths)
        except Exception as exc:
            run = self.store.get("lab_run", run_id)
            unknown = any(
                item["write"] and item["status"] in ("sent", "unknown") for item in run["actions"]
            )
            if run.get("child_job_id"):
                unknown |= self.store.get("job", run["child_job_id"])["status"] == "needs_attention"
            code = exc.code if isinstance(exc, DomainError) else "INTERNAL_ERROR"
            status = (
                "needs_attention" if unknown else ("cancelled" if code == "CANCELLED" else "failed")
            )
            outcome = {
                "status": status,
                "finished_at": now(),
                "error": exc.as_dict()
                if isinstance(exc, DomainError)
                else {"code": code, "message": type(exc).__name__},
            }
            self.store.patch("lab_run", run_id, {"error": outcome["error"]})
            state = (
                self.store.get("runtime_state", run_id)
                if self._has_state(run_id)
                else {"running": False}
            )
            if not unknown and not state["running"] and not state.get("opened", False):
                self._unreserve(run)
            try:
                paths = self._write_report(run_id)
                outcome["report"] = paths
            except OSError:
                outcome["report_error"] = "REPORT_WRITE_FAILED"
            self.store.patch("lab_run", run_id, outcome)
        finally:
            if child is not None:
                child.close()

    def _complete(self, run_id, paths):
        with self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            run = json.loads(
                db.execute(
                    "SELECT body FROM objects WHERE kind='lab_run' AND id=?", (run_id,)
                ).fetchone()[0]
            )
            if run["cancel_requested"]:
                raise DomainError("CANCELLED", "Run cancelled before terminal commit")
            if run["status"] in TERMINAL:
                raise DomainError("RUN_NOT_ACTIVE", "Run is already terminal")
            if (
                datetime.now(UTC) - datetime.fromisoformat(run["created_at"])
            ).total_seconds() > 300:
                raise DomainError("RUN_TIMEOUT", "Software run exceeded its 300 second budget")
            policy = json.loads(
                db.execute(
                    "SELECT body FROM objects WHERE kind='run_policy' AND id=?", (run["policy_id"],)
                ).fetchone()[0]
            )
            self._validate_policy(policy, run["request_digest"])
            run.update(status="succeeded", phase="finished", finished_at=now(), report=paths)
            db.execute(
                "UPDATE objects SET body=? WHERE kind='lab_run' AND id=?", (canonical(run), run_id)
            )

    def _has_state(self, run_id):
        try:
            self.store.get("runtime_state", run_id)
            return True
        except DomainError as exc:
            if exc.code != "NOT_FOUND":
                raise
            return False

    def release(self, run_id):
        """Local reconciliation: stop only this run's synthetic resources."""
        RunArgs(run_id=run_id)
        run = self.store.get("lab_run", run_id)
        if run["status"] not in TERMINAL:
            raise DomainError("RUN_BUSY", "Cancel and wait for the run before releasing it")
        profile = RuntimeProfile.model_validate(run["profile_snapshot"])
        scenario = get_scenario(run["request"]["scenario_id"], run["request"]["scenario_revision"])
        driver = self.driver_factory(self.store, run_id, profile, scenario)
        state = driver.observe()
        if state["run_id"] != run_id:
            raise DomainError("RESOURCE_OWNER_MISMATCH", "Resource does not belong to this run")
        driver.stop_devices()
        if driver.observe()["running"]:
            raise DomainError("CLEANUP_UNCONFIRMED", "Cannot confirm stopped resources")
        self._unreserve(run)
        self.store.patch("lab_run", run_id, {"released_at": now()})
        return {"run_id": run_id, "released": True, "execution_scope": "test"}

    def recover_interrupted(self):
        for run in self.store.all("lab_run"):
            if run["status"] in TERMINAL:
                continue
            for action in run["actions"]:
                if action["status"] == "sent":
                    action["status"] = "unknown"
            self.store.patch(
                "lab_run",
                run["id"],
                {
                    "status": "needs_attention",
                    "actions": run["actions"],
                    "finished_at": now(),
                    "error": {
                        "code": "RUN_INTERRUPTED",
                        "message": "Reconcile resources; actions were not replayed",
                    },
                },
            )
