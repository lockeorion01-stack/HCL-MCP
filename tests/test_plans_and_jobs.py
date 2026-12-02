import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from hcl_mcp.backends import DemoBackend
from hcl_mcp.errors import DomainError, UncertainWrite
from hcl_mcp.models import Plan
from hcl_mcp.planner import verify_seal
from hcl_mcp.storage import digest
from tests.conftest import execute, wait_job


def test_complete_demo_and_recovery(service, intent):
    plan = service.create_plan(intent)
    assert len(plan["steps"]) == 5
    job = execute(service, plan)
    assert job["status"] == "succeeded"
    assert job["execution_scope"] == "demo"
    assert job["live_acceptance_passed"] is False
    assert {c["kind"] for c in job["checks"]} == {"runtime_config", "persistence"}
    assert all(c["status"] == "passed" for c in job["checks"])
    assert service.create_plan(intent)["steps"] == []
    recovery = service.create_recovery_plan(job["id"])
    recovered = execute(service, recovery, "recover")
    assert recovered["status"] == "succeeded"
    state = service.inspect_device("test-lab", "sw1")["state"]
    assert "10" not in state["vlans"]
    assert state["ports"]["GigabitEthernet1/0/1"]["vlan"] == 1
    assert service.inspect_device("test-lab", "r1")["state"]["ospf"] == {}


def test_drift_blocks_before_first_write(service, intent):
    plan = service.create_plan(intent)
    state = service.store.get("demo_state", "test-lab:sw1")
    state["running"]["vlans"]["99"] = {"name": "manual"}
    service.store.put("demo_state", "test-lab:sw1", state, "test-lab", replace=True)
    with pytest.raises(DomainError, match="Configuration or identity changed"):
        service.validate_plan(plan["id"])
    job = execute(service, plan)
    assert job["error"]["code"] == "PLAN_STALE"
    assert job["journal"] == []


def test_registration_drift_is_rejected_before_connecting(service, intent):
    plan = service.create_plan(intent)
    service.store.patch("lab", "test-lab", {"name": "Changed registration"})
    service.backend_factory = lambda lab: pytest.fail("Stale plan must not connect")
    job = execute(service, plan)
    assert job["error"]["code"] == "PLAN_STALE"
    assert job["journal"] == []


def test_unexpected_exception_after_send_is_unknown(service, intent):
    plan = service.create_plan(intent)

    class BrokenDriver(DemoBackend):
        def apply(self, lab, device, step):
            super().apply(lab, device, step)
            raise RuntimeError("driver crashed after send")

    service.backend_factory = lambda lab: BrokenDriver(service.store)
    job = execute(service, plan)
    assert job["status"] == "needs_attention"
    assert job["journal"][0]["status"] == "unknown"
    service.backend_factory = None
    assert len(service.create_recovery_plan(job["id"])["steps"]) == 1


def test_grant_is_bound_and_hash_checked(service, intent):
    first, second = service.create_plan(intent), service.create_plan(intent)
    grant = service.grant(first["id"])
    with pytest.raises(DomainError) as error:
        service.execute_plan(second["id"], grant["id"], "bad", second["digest"])
    assert error.value.code == "GRANT_SCOPE"
    with pytest.raises(DomainError) as error:
        service.execute_plan(first["id"], grant["id"], "bad", "0" * 64)
    assert error.value.code == "PLAN_HASH_MISMATCH"
    service.store.patch("grant", grant["id"], {"expires_at": "2000-01-01T00:00:00+00:00"})
    with pytest.raises(DomainError) as error:
        service.execute_plan(first["id"], grant["id"], "expired", first["digest"])
    assert error.value.code == "GRANT_EXPIRED"


def test_concurrent_duplicate_submissions_are_one_job(service, intent):
    plan = service.create_plan(intent)
    grant = service.grant(plan["id"])
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(
            pool.map(
                lambda _: service.execute_plan(plan["id"], grant["id"], "same-key", plan["digest"]),
                range(12),
            )
        )
    ids = {r["job_id"] for r in results}
    assert len(ids) == 1
    job = wait_job(service, ids.pop())
    assert len(job["journal"]) == 5
    other = service.create_plan(intent)
    with pytest.raises(DomainError) as error:
        service.execute_plan(other["id"], grant["id"], "same-key", other["digest"])
    assert error.value.code == "IDEMPOTENCY_CONFLICT"
    with pytest.raises(DomainError) as error:
        service.execute_plan(plan["id"], grant["id"], "new-key", plan["digest"])
    assert error.value.code == "GRANT_USED"


def test_unknown_write_is_not_retried_and_can_be_reconciled(service, intent):
    plan = service.create_plan(intent)

    class LostReceipt(DemoBackend):
        count = 0

        def apply(self, lab, device, step):
            self.count += 1
            super().apply(lab, device, step)
            raise UncertainWrite()

    backend = LostReceipt(service.store)
    service.backend_factory = lambda lab: backend
    job = execute(service, plan)
    assert backend.count == 1
    assert job["status"] == "needs_attention"
    assert job["journal"][0]["status"] == "unknown"
    service.backend_factory = None
    recovery = service.create_recovery_plan(job["id"])
    assert len(recovery["steps"]) == 1
    assert execute(service, recovery, "recover-unknown")["status"] == "succeeded"


def test_save_receipt_does_not_imply_persistence(service, intent):
    plan = service.create_plan(intent)

    class NoSave(DemoBackend):
        def save(self, lab, device):
            return {"output": "success"}

    service.backend_factory = lambda lab: NoSave(service.store)
    job = execute(service, plan)
    assert job["status"] == "partial"
    assert any(c["kind"] == "persistence" and c["status"] == "unknown" for c in job["checks"])


def test_demo_does_not_claim_traffic_or_save_after_failed_required_probe(service, intent):
    intent["probes"] = [{"device_id": "r1", "target": "10.10.10.2"}]
    job = execute(service, service.create_plan(intent))
    assert job["status"] == "partial"
    assert job["saves"] == []
    assert any(c["kind"] == "traffic" and c["status"] == "unknown" for c in job["checks"])


def test_cancel_stops_at_boundary_and_busy_lab_rejected(service, intent):
    plan = service.create_plan(intent)
    started, release = threading.Event(), threading.Event()

    class Blocking(DemoBackend):
        def apply(self, lab, device, step):
            started.set()
            assert release.wait(5)
            return super().apply(lab, device, step)

    service.backend_factory = lambda lab: Blocking(service.store)
    grant = service.grant(plan["id"])
    key = service.execute_plan(plan["id"], grant["id"], "blocked", plan["digest"])["job_id"]
    try:
        assert started.wait(5)
        with pytest.raises(DomainError) as error:
            service.inspect_device("test-lab", "sw1")
        assert error.value.code == "LAB_BUSY"
        assert service.cancel_job(key)["status"] == "cancel_requested"
    finally:
        release.set()
    job = wait_job(service, key)
    assert job["status"] == "cancelled"
    assert len(job["journal"]) == 1


def test_recovery_does_not_overwrite_manual_target_change(service, intent):
    job = execute(service, service.create_plan(intent))
    state = service.store.get("demo_state", "test-lab:sw1")
    state["running"]["vlans"]["10"]["name"] = "manual"
    service.store.put("demo_state", "test-lab:sw1", state, "test-lab", replace=True)
    with pytest.raises(DomainError) as error:
        service.create_recovery_plan(job["id"])
    assert error.value.code == "RECOVERY_CONFLICT"


def test_interrupted_jobs_are_not_auto_replayed(service):
    service.store.put(
        "job",
        "job-crash",
        {
            "id": "job-crash",
            "status": "running",
            "journal": [{"index": 0, "status": "sent"}],
            "saves": [],
        },
        "test-lab",
    )
    service.recover_interrupted()
    job = service.store.get("job", "job-crash")
    assert job["status"] == "needs_attention"
    assert job["journal"][0]["status"] == "unknown"


def test_plan_tamper_and_unexposed_authorization(service, intent):
    plan = service.create_plan(intent)
    plan["steps"][0]["commands"] = ["malicious"]
    with pytest.raises(DomainError):
        verify_seal(Plan.model_validate(plan))
    for method in ("grant", "hcl_grant", "register", "__getattribute__"):
        with pytest.raises(DomainError) as error:
            service.dispatch(method, {})
        assert error.value.code == "UNKNOWN_METHOD"
    assert len(digest(plan)) == 64
