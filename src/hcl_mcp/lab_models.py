from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from hcl_mcp.models import Identifier, Model


class RunPreview(Model):
    profile_id: Identifier
    scenario_id: Identifier = "ospf-pair"
    scenario_revision: str = Field(default="1", min_length=1, max_length=40)
    retention: Literal["stop", "retain"] = "stop"


class RunSubmit(RunPreview):
    request_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy_id: str = Field(pattern=r"^policy-[a-f0-9]{32}$")
    idempotency_key: str = Field(min_length=1, max_length=128)


class RunArgs(Model):
    run_id: str = Field(pattern=r"^run-[a-f0-9]{32}$")


class RunPage(RunArgs):
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=1_000_000)


class RunAction(Model):
    phase: Identifier
    write: bool
    status: Literal["prepared", "sent", "confirmed", "unknown", "failed"]
    at: str | None = None
    confirmed_at: str | None = None
    receipt_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    evidence_ref: str | None = Field(default=None, pattern=r"^ev-[a-f0-9]{32}$")


class LabRunRecord(Model):
    schema_version: Literal["1.0"] = "1.0"
    id: str = Field(pattern=r"^run-[a-f0-9]{32}$")
    request: RunPreview
    request_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    profile_snapshot: dict[str, Any]
    profile_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    scenario_digest: str = Field(pattern=r"^[a-f0-9]{64}$")
    policy_id: str = Field(pattern=r"^policy-[a-f0-9]{32}$")
    status: Literal[
        "queued", "running", "succeeded", "failed", "partial", "cancelled", "needs_attention"
    ]
    phase: Identifier
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    released_at: str | None = None
    cancel_requested: bool = False
    execution_scope: Literal["test"] = "test"
    test_observations_only: Literal[True] = True
    hcl_runtime_verified: Literal[False] = False
    live_acceptance_passed: Literal[False] = False
    failure_cleanup: Literal["retain_for_review"] = "retain_for_review"
    actions: list[RunAction] = Field(default_factory=list)
    checks: list[dict[str, Any]] = Field(default_factory=list)
    project: dict[str, Any] | None = None
    lab_id: Identifier | None = None
    plan_id: str | None = None
    plan_digest: str | None = None
    child_job_id: str | None = None
    report: dict[str, str] | None = None
    report_error: str | None = None
    error: dict[str, Any] | None = None
