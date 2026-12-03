import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from hcl_mcp.errors import DomainError, UncertainWrite
from hcl_mcp.hcl_runtime import FixtureBackend, RuntimeProfile
from hcl_mcp.hcl_runtime import TestRuntimeDriver as RuntimeDriver
from hcl_mcp.lab_project import tree_digest
from hcl_mcp.lab_scenarios import get_scenario


@pytest.fixture
def manager(service, tmp_path):
    root = tmp_path / "运行目录"
    root.mkdir()
    manager = service.lab_runs
    manager.register_profile({"id": "test-runtime", "driver": "test", "run_root": str(root)})
    return manager


def request(manager, *, retention="stop", max_runs=1):
    data = {"profile_id": "test-runtime", "retention": retention}
    preview = manager.preview(data)
    policy = manager.authorize(data, allow_test_driver=True, max_runs=max_runs)
    return {
        **data,
        "request_digest": preview["request_digest"],
        "policy_id": policy["id"],
        "idempotency_key": "request-1",
    }


def wait_run(manager, run_id, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        run = manager.store.get("lab_run", run_id)
        if run["status"] in ("succeeded", "partial", "failed", "cancelled", "needs_attention"):
            return run
        time.sleep(0.02)
    raise AssertionError("Lab run did not reach a terminal state")


def test_full_software_run_reports_initial_and_cold_reopen_checks(manager):
    preview = manager.preview({"profile_id": "test-runtime"})
    assert preview["test_observations_only"]
    assert preview["scenario"]["intent"]["route_checks"]
    result = manager.submit(request(manager))
    run = wait_run(manager, result["run_id"])
    assert run["status"] == "succeeded", run.get("error")
    assert run["execution_scope"] == "test"
    assert run["hcl_runtime_verified"] is False
    assert run["live_acceptance_passed"] is False
    assert len(run["checks"]) == 36
    assert all(check["status"] == "passed" for check in run["checks"])
    assert {check["phase"] for check in run["checks"]} == {"initial", "reopened"}
    assert run["project"]["format"] == "test-bundle"
    assert manager.store.get("runtime_state", run["id"])["running"] is False
    report = json.loads(Path(run["report"]["json_path"]).read_text(encoding="utf-8"))
    assert report["test_observations_only"]
    assert "status" not in report
    assert Path(run["report"]["markdown_path"]).is_file()
    page = manager.get(run["id"], limit=1)
    assert page["checks_next_offset"] == 1
    assert page["checks_total"] == 36
    assert len(page["actions"]) == 1
    for action in run["actions"]:
        assert action["evidence_ref"].startswith("ev-")
        assert len(action["receipt_digest"]) == 64
        assert manager.service.get_evidence(action["evidence_ref"])["encrypted"] is True


def test_authorization_is_local_bounded_and_exact(manager):
    data = {"profile_id": "test-runtime"}
    with pytest.raises(DomainError) as error:
        manager.authorize(data)
    assert error.value.code == "TEST_DRIVER_AUTH_REQUIRED"
    submitted = request(manager)
    wrong = {**submitted, "policy_id": "policy-" + "0" * 32}
    with pytest.raises(DomainError) as error:
        manager.submit(wrong)
    assert error.value.code == "POLICY_REQUIRED"
    assert not list(manager.profile("test-runtime").run_root.iterdir())
    for method in ("hcl_authorize_lab_run", "hcl_register_profile", "hcl_release_lab_run", "grant"):
        with pytest.raises(DomainError) as error:
            manager.service.dispatch(method, {})
        assert error.value.code == "UNKNOWN_METHOD"
    run = wait_run(manager, manager.submit(submitted)["run_id"])
    assert run["status"] == "succeeded"
    with pytest.raises(DomainError) as error:
        manager.submit({**submitted, "idempotency_key": "request-2"})
    assert error.value.code == "POLICY_EXHAUSTED"


def test_parallel_retry_consumes_one_policy_attempt(manager):
    data = request(manager)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda unused: manager.submit(data), range(12)))
    assert len({row["run_id"] for row in results}) == 1
    run = wait_run(manager, results[0]["run_id"])
    assert run["status"] == "succeeded"
    assert manager.store.get("run_policy", data["policy_id"])["used_runs"] == 1
    with pytest.raises(DomainError) as error:
        manager.submit({**data, "retention": "retain"})
    assert error.value.code == "IDEMPOTENCY_CONFLICT"


@pytest.mark.parametrize("change", ["revoked", "expired", "wrong_scope"])
def test_invalid_policy_never_allocates_run_or_resources(manager, change):
    data = request(manager)
    values = {
        "revoked": {"revoked": True},
        "expired": {"expires_at": "2000-01-01T00:00:00+00:00"},
        "wrong_scope": {"request_digest": "0" * 64},
    }[change]
    manager.store.patch("run_policy", data["policy_id"], values)
    with pytest.raises(DomainError):
        manager.submit(data)
    assert list(manager.store.all("lab_run")) == []
    assert not list(manager.profile("test-runtime").run_root.iterdir())


def test_native_lifecycle_remains_disabled_even_with_an_executable(manager, tmp_path):
    executable = tmp_path / "HCL.exe"
    executable.write_bytes(b"not executed")
    profile = manager.profile("test-runtime").model_dump(mode="json")
    profile.update(id="native", driver="hcl", hcl_executable=str(executable))
    manager.register_profile(profile)
    preview = manager.preview({"profile_id": "native"})
    assert preview["ready"] is False
    assert preview["gaps"]
    assert manager.inspect("native")["hcl_executable"]["exists"] is True
    with pytest.raises(DomainError) as error:
        manager.authorize({"profile_id": "native"}, allow_test_driver=True)
    assert error.value.code == "LIFECYCLE_UNVERIFIED"
    with pytest.raises(DomainError) as error:
        manager.submit(
            {
                "profile_id": "native",
                "request_digest": preview["request_digest"],
                "policy_id": "policy-" + "0" * 32,
                "idempotency_key": "native",
            }
        )
    assert error.value.code == "LIFECYCLE_UNVERIFIED"


def test_retained_runtime_requires_explicit_local_release(manager):
    data = request(manager, retention="retain", max_runs=2)
    run = wait_run(manager, manager.submit(data)["run_id"])
    assert run["status"] == "succeeded"
    assert manager.store.get("runtime_state", run["id"])["running"]
    report = json.loads(Path(run["report"]["json_path"]).read_text(encoding="utf-8"))
    assert report["retention"] == "retain"
    assert report["runtime_state"]["running"] is True
    with pytest.raises(DomainError) as error:
        manager.submit({**data, "idempotency_key": "other"})
    assert error.value.code == "RUNTIME_BUSY"
    with pytest.raises(DomainError):
        manager.register_profile(manager.profile("test-runtime").model_dump(mode="json"))
    assert manager.release(run["id"])["released"]
    second = wait_run(manager, manager.submit({**data, "idempotency_key": "other"})["run_id"])
    assert second["status"] == "succeeded"
    manager.release(second["id"])


def test_cancellation_is_observed_before_the_next_action(manager):
    entered, release = threading.Event(), threading.Event()

    class Blocking(RuntimeDriver):
        def start_devices(self):
            entered.set()
            assert release.wait(5)
            return super().start_devices()

    manager.driver_factory = Blocking
    run_id = manager.submit(request(manager))["run_id"]
    try:
        assert entered.wait(5)
        assert manager.cancel(run_id)["status"] == "cancel_requested"
    finally:
        release.set()
    run = wait_run(manager, run_id)
    assert run["status"] == "cancelled"
    assert "child_job_id" not in run
    assert manager.release(run_id)["released"]


def test_cancel_prepared_action_never_dispatches_it(manager, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    starts = []
    original = manager.store.patch

    class Driver(RuntimeDriver):
        def start_devices(self):
            starts.append(1)
            return super().start_devices()

    def patch(kind, key, values):
        result = original(kind, key, values)
        if kind == "lab_run" and values.get("phase") == "start":
            entered.set()
            assert release.wait(5)
        return result

    manager.driver_factory = Driver
    monkeypatch.setattr(manager.store, "patch", patch)
    run_id = manager.submit(request(manager))["run_id"]
    try:
        assert entered.wait(5)
        manager.cancel(run_id)
    finally:
        release.set()
    run = wait_run(manager, run_id)
    assert run["status"] == "cancelled"
    assert starts == []
    assert run["actions"][-1]["status"] == "prepared"
    manager.release(run_id)


def test_unknown_lifecycle_action_is_not_repeated_or_released_automatically(manager):
    attempts = []

    class LostReceipt(RuntimeDriver):
        def start_devices(self):
            attempts.append(1)
            super().start_devices()
            raise UncertainWrite()

    manager.driver_factory = LostReceipt
    data = request(manager)
    run_id = manager.submit(data)["run_id"]
    run = wait_run(manager, run_id)
    assert run["status"] == "needs_attention"
    assert attempts == [1]
    assert next(row for row in run["actions"] if row["phase"] == "start")["status"] == "unknown"
    assert manager.submit(data)["run_id"] == run_id
    assert attempts == [1]
    manager.release(run_id)


def test_unknown_route_observation_prevents_save_and_cold_reopen(manager):
    class UnknownRoutes(FixtureBackend):
        def routing_table(self, lab, device):
            return {"recognized": False, "routes": []}

    class Driver(RuntimeDriver):
        def backend(self):
            return UnknownRoutes(self.store, self.scenario.observations)

    manager.driver_factory = Driver
    run = wait_run(manager, manager.submit(request(manager))["run_id"])
    assert run["status"] == "failed"
    assert manager.store.get("job", run["child_job_id"])["saves"] == []
    assert not any(action["phase"] == "cold_reopen" for action in run["actions"])
    manager.release(run["id"])


def test_report_failure_is_not_success(manager, monkeypatch):
    def broken(run_id):
        raise OSError("Report disk unavailable")

    monkeypatch.setattr(manager, "_write_report", broken)
    run = wait_run(manager, manager.submit(request(manager))["run_id"])
    assert run["status"] == "failed"
    assert run["report_error"] == "REPORT_WRITE_FAILED"
    assert "report" not in run


def test_cancel_during_report_is_serialized_before_success(manager, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = manager._write_report

    def report(run_id):
        entered.set()
        assert release.wait(5)
        return original(run_id)

    monkeypatch.setattr(manager, "_write_report", report)
    run_id = manager.submit(request(manager))["run_id"]
    try:
        assert entered.wait(5)
        manager.cancel(run_id)
    finally:
        release.set()
    assert wait_run(manager, run_id)["status"] == "cancelled"


def test_cold_reopen_failure_is_reported_instead_of_initial_success(manager):
    class Driver(RuntimeDriver):
        def cold_reopen(self, lab, project):
            result = super().cold_reopen(lab, project)
            key = f"{lab.id}:r1"
            state = self.store.get("demo_state", key)
            state["running"]["addresses"].pop("LoopBack0")
            self.store.put("demo_state", key, state, lab.id, replace=True)
            return result

    manager.driver_factory = Driver
    run = wait_run(manager, manager.submit(request(manager))["run_id"])
    assert run["status"] == "failed"
    assert run["error"]["code"] == "REOPEN_VERIFICATION_FAILED"
    assert any(
        check["phase"] == "reopened" and check["status"] == "failed" for check in run["checks"]
    )
    manager.release(run["id"])


def test_changed_profile_invalidates_preview_and_policy(manager):
    data = request(manager)
    profile = manager.profile("test-runtime").model_dump(mode="json")
    profile["revision"] = "2"
    manager.register_profile(profile)
    with pytest.raises(DomainError) as error:
        manager.submit(data)
    assert error.value.code == "REQUEST_STALE"


def test_template_copy_and_drift_detection(manager, tmp_path):
    template = tmp_path / "template"
    template.mkdir()
    original = template / "original.net"
    original.write_text("untouched native fields", encoding="utf-8")
    profile = manager.profile("test-runtime").model_dump(mode="json")
    profile.update(template_path=str(template))
    manager.register_profile(profile)
    original_digest = tree_digest(template)
    run = wait_run(manager, manager.submit(request(manager))["run_id"])
    assert run["status"] == "succeeded"
    assert (
        Path(run["project"]["project_path"]) / "original.net"
    ).read_text() == "untouched native fields"
    assert tree_digest(template) == original_digest
    original.write_text("manual edit", encoding="utf-8")
    with pytest.raises(DomainError) as error:
        manager.preview({"profile_id": "test-runtime"})
    assert error.value.code == "TEMPLATE_STALE"


def test_profile_paths_are_local_explicit_and_authorized(manager, tmp_path):
    with pytest.raises(ValidationError):
        RuntimeProfile(id="relative", driver="test", run_root="relative")
    outside = tmp_path.parent / "not-authorized"
    outside.mkdir(exist_ok=True)
    with pytest.raises(DomainError) as error:
        manager.register_profile({"id": "outside", "driver": "test", "run_root": str(outside)})
    assert error.value.code == "PATH_DENIED"
    with pytest.raises(DomainError):
        get_scenario("ospf-pair", "unreviewed-revision")


def test_interrupted_run_is_quarantined_without_replaying_actions(manager):
    data = request(manager, retention="retain")
    run = wait_run(manager, manager.submit(data)["run_id"])
    actions = run["actions"] + [{"phase": "external", "write": True, "status": "sent"}]
    manager.store.patch("lab_run", run["id"], {"status": "running", "actions": actions})
    manager.recover_interrupted()
    recovered = manager.get(run["id"], limit=100)
    assert recovered["status"] == "needs_attention"
    assert recovered["actions"][-1]["status"] == "unknown"
    assert recovered["error"]["code"] == "RUN_INTERRUPTED"
    assert manager.store.get("runtime_state", run["id"])["running"] is True
    manager.release(run["id"])
