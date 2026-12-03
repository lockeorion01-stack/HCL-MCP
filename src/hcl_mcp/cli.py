from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import time
from pathlib import Path

from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError
from hcl_mcp.models import Lab
from hcl_mcp.projects import load_data, register
from hcl_mcp.service import TERMINAL, Service
from hcl_mcp.storage import Store
from hcl_mcp.worker import WorkerClient


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def wait_for_job(client, job_id, timeout=300):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.call("hcl_get_job", job_id=job_id)
        if job["status"] in TERMINAL:
            return job
        time.sleep(0.1)
    raise DomainError("WAIT_TIMEOUT", "Job may still be running; query it by job_id", job_id=job_id)


def parser():
    p = argparse.ArgumentParser(description="H3C HCL MCP local workbench")
    p.add_argument("--home", type=Path, help="Private state directory (or HCL_MCP_HOME)")
    sub = p.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Initialize local state and allowed project roots")
    init.add_argument("--root", action="append", type=Path, required=True)
    sub.add_parser("server", help="Run the MCP stdio facade")
    sub.add_parser("worker", help="Run the single-instance worker in foreground")
    sub.add_parser("stop", help="Gracefully stop this workbench's worker")
    sub.add_parser("doctor", help="Inspect runtime")
    sub.add_parser("projects", help="List registered and discoverable projects")
    project = sub.add_parser("project", help="Generate offline native HCL .net import projects")
    project_commands = project.add_subparsers(dest="project_command", required=True)
    catalog = project_commands.add_parser(
        "catalog", help="List models and native ports for a target HCL version"
    )
    catalog.add_argument("--target-version", choices=("3.0.1", "5.10.4"), default="3.0.1")
    validate = project_commands.add_parser(
        "validate", help="Independently check a specified .net file"
    )
    validate.add_argument("project_file", help="Absolute path in an authorized root")
    validate.add_argument("--expected-version", choices=("3.0.1", "5.10.4"))
    validate.add_argument("--expected-sha256")
    validate.add_argument("--expected-topology-digest")
    for name in ("preview", "create"):
        command = project_commands.add_parser(name)
        command.add_argument(
            "path", type=Path, help="Topology request JSON/YAML in an authorized root"
        )
        if name == "create":
            command.add_argument(
                "--digest", required=True, help="Exact request_digest from preview"
            )
    reg = sub.add_parser("register", help="Trust a local manifest or read-only HCL project")
    reg.add_argument("path", type=Path)
    reg.add_argument(
        "--replace",
        action="store_true",
        help="Replace a quiescent lab registration and invalidate old plans",
    )
    topo = sub.add_parser("topology")
    topo.add_argument("lab_id")
    plan = sub.add_parser("plan")
    plan.add_argument("path", type=Path)
    grant = sub.add_parser(
        "grant", help="Locally authorize one immutable plan; not exposed over MCP"
    )
    grant.add_argument("plan_id")
    grant.add_argument("--minutes", type=int, default=30)
    grant.add_argument(
        "--allow-live", action="store_true", help="Explicitly authorize unverified live driver use"
    )
    apply = sub.add_parser("apply")
    apply.add_argument("plan_id")
    apply.add_argument("--grant", required=True)
    apply.add_argument("--key", required=True)
    apply.add_argument("--wait", action="store_true")
    jobs = sub.add_parser("jobs")
    jobs.add_argument("--lab-id")
    for cmd in ("job", "cancel", "recover", "report"):
        command = sub.add_parser(cmd)
        command.add_argument("job_id")
    checks = sub.add_parser("checks")
    checks.add_argument("plan_id")
    credential = sub.add_parser(
        "credential", help="Store a secret in the OS keyring using hidden input"
    )
    credential.add_argument("reference")
    credential.add_argument("--username", required=True)
    sub.add_parser("demo", help="Run an isolated configuration simulator workflow")
    sub.add_parser("mcp-config", help="Print an absolute-path MCP client configuration")
    runtime = sub.add_parser("lab-runtime", help="Inspect or locally register a runtime profile")
    runtime_commands = runtime.add_subparsers(dest="runtime_command", required=True)
    runtime_register = runtime_commands.add_parser("register")
    runtime_register.add_argument("path", type=Path)
    runtime_inspect = runtime_commands.add_parser("inspect")
    runtime_inspect.add_argument("profile_id", nargs="?")
    run = sub.add_parser("lab-run", help="Durable, explicitly software-only scenario runs")
    run_commands = run.add_subparsers(dest="run_command", required=True)
    for name in ("preview", "authorize", "submit"):
        command = run_commands.add_parser(name)
        command.add_argument("--profile", required=True)
        command.add_argument("--scenario", default="ospf-pair")
        command.add_argument("--revision", default="1")
        command.add_argument("--retention", choices=("stop", "retain"), default="stop")
        if name == "authorize":
            command.add_argument("--minutes", type=int, default=30)
            command.add_argument("--max-runs", type=int, default=1)
            command.add_argument("--allow-test-driver", action="store_true")
        if name == "submit":
            command.add_argument("--digest", required=True)
            command.add_argument("--policy", required=True)
            command.add_argument("--key", required=True)
            command.add_argument("--wait", action="store_true")
    for name in ("status", "cancel", "release"):
        command = run_commands.add_parser(name)
        command.add_argument("run_id")
        if name == "status":
            command.add_argument("--limit", type=int, default=25)
            command.add_argument("--offset", type=int, default=0)
    revoke = run_commands.add_parser("revoke")
    revoke.add_argument("policy_id")
    return p


def main():
    args = parser().parse_args()
    try:
        if args.command == "init":
            default = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "HclMcp"
            home = Path(args.home or os.environ.get("HCL_MCP_HOME", default)).resolve()
            if (home / "settings.json").exists():
                raise DomainError(
                    "ALREADY_INITIALIZED", "Use the existing home or choose a new one"
                )
            settings = Settings(home, tuple(p.resolve(strict=True) for p in args.root))
            settings.initialize()
            emit({"home": str(home), "roots": [str(r) for r in settings.roots]})
            return
        settings = Settings.load(args.home)
        client = WorkerClient(settings)
        if args.command == "server":
            from hcl_mcp.server import create_server

            create_server(settings).run(transport="stdio")
            return
        if args.command == "worker":
            from hcl_mcp.worker import serve

            serve(settings)
            return
        if args.command == "lab-runtime":
            service = Service(settings)
            try:
                if args.runtime_command == "register":
                    result = service.lab_runs.register_profile(
                        load_data(settings.allowed_path(args.path))
                    )
                else:
                    result = service.lab_runs.inspect(args.profile_id)
                emit(result)
            finally:
                service.close()
            return
        if args.command == "lab-run":
            if args.run_command in ("authorize", "revoke", "release"):
                service = Service(settings)
                try:
                    if args.run_command == "authorize":
                        request = {
                            "profile_id": args.profile,
                            "scenario_id": args.scenario,
                            "scenario_revision": args.revision,
                            "retention": args.retention,
                        }
                        result = service.lab_runs.authorize(
                            request,
                            minutes=args.minutes,
                            max_runs=args.max_runs,
                            allow_test_driver=args.allow_test_driver,
                        )
                    elif args.run_command == "revoke":
                        result = service.lab_runs.revoke(args.policy_id)
                    else:
                        result = service.lab_runs.release(args.run_id)
                    emit(result)
                finally:
                    service.close()
                return
            if args.run_command in ("preview", "submit"):
                request = {
                    "profile_id": args.profile,
                    "scenario_id": args.scenario,
                    "scenario_revision": args.revision,
                    "retention": args.retention,
                }
                method = "preview_lab_run"
                if args.run_command == "submit":
                    request.update(
                        request_digest=args.digest, policy_id=args.policy, idempotency_key=args.key
                    )
                    method = "submit_lab_run"
                result = client.call("hcl_" + method, **request)
                if args.run_command == "submit" and args.wait:
                    deadline = time.monotonic() + 360
                    while time.monotonic() < deadline:
                        run = client.call("hcl_get_lab_run", run_id=result["run_id"])
                        if run["status"] in TERMINAL:
                            emit(run)
                            if run["status"] != "succeeded":
                                raise SystemExit(1)
                            return
                        time.sleep(0.1)
                    raise DomainError("WAIT_TIMEOUT", "Run may still be active; query its run_id")
            elif args.run_command == "status":
                result = client.call(
                    "hcl_get_lab_run", run_id=args.run_id, limit=args.limit, offset=args.offset
                )
            else:
                result = client.call("hcl_cancel_lab_run", run_id=args.run_id)
            emit(result)
            return
        if args.command == "stop":
            emit(client.stop())
        elif args.command == "project":
            if args.project_command == "validate":
                result = client.call(
                    "hcl_validate_project_file",
                    project_file=args.project_file,
                    expected_version=args.expected_version,
                    expected_sha256=args.expected_sha256,
                    expected_topology_digest=args.expected_topology_digest,
                )
                emit(result)
                if not result["valid"]:
                    raise SystemExit(1)
            elif args.project_command == "catalog":
                emit(client.call("hcl_get_project_catalog", target_version=args.target_version))
            else:
                request = load_data(settings.allowed_path(args.path))
                if args.project_command == "create":
                    request["request_digest"] = args.digest
                emit(client.call(f"hcl_{args.project_command}_project", **request))
        elif args.command == "register":
            emit(register(settings, Store(settings.home), args.path, replace=args.replace))
        elif args.command == "grant":
            service = Service(settings)
            try:
                emit(service.grant(args.plan_id, minutes=args.minutes, allow_live=args.allow_live))
            finally:
                service.close()
        elif args.command == "credential":
            # Validate the reference without persisting a password to a file or argument.
            import keyring

            from hcl_mcp.models import Endpoint

            Endpoint(
                transport="ssh",
                host="127.0.0.1",
                port=22,
                credential_ref=args.reference,
                expected_sysname="validation",
                expected_version="validation",
            )
            password = getpass.getpass("Device password (stored in OS keyring): ")
            keyring.set_password(
                "hcl-mcp",
                args.reference,
                json.dumps({"username": args.username, "password": password}),
            )
            emit({"credential_ref": args.reference, "stored": True})
        elif args.command == "mcp-config":
            emit(
                {
                    "mcpServers": {
                        "hcl": {
                            "command": sys.executable,
                            "args": ["-m", "hcl_mcp", "--home", str(settings.home), "server"],
                            "env": {"PYTHONUTF8": "1"},
                        }
                    }
                }
            )
        elif args.command == "demo":
            store = Store(settings.home)
            lab = Lab(
                id="demo-lab",
                name="Configuration-only simulator",
                backend="demo",
                devices=[
                    {
                        "id": "sw1",
                        "name": "SW1",
                        "model": "demo-switch",
                        "interfaces": ["GigabitEthernet1/0/1", "GigabitEthernet1/0/2"],
                    },
                    {
                        "id": "r1",
                        "name": "R1",
                        "model": "demo-router",
                        "interfaces": ["GigabitEthernet0/0", "GigabitEthernet0/1"],
                    },
                ],
            )
            try:
                store.put("lab", lab.id, lab.model_dump(mode="json"), lab.id)
            except DomainError as exc:
                if exc.code != "ALREADY_EXISTS":
                    raise
                if store.get("lab", lab.id) != lab.model_dump(mode="json"):
                    raise DomainError(
                        "LAB_CONFLICT", "Existing demo-lab has a different definition"
                    ) from exc
            intent = {
                "lab_id": lab.id,
                "devices": [
                    {
                        "device_id": "sw1",
                        "vlans": [{"id": 10, "name": "users"}],
                        "ports": [
                            {"interface": "GigabitEthernet1/0/1", "mode": "access", "vlan": 10}
                        ],
                    },
                    {
                        "device_id": "r1",
                        "addresses": [{"interface": "GigabitEthernet0/0", "cidr": "10.10.10.1/24"}],
                        "ospf": {
                            "process": 1,
                            "router_id": "10.255.255.1",
                            "networks": [{"network": "10.10.10.0/24", "area": 0}],
                        },
                    },
                ],
            }
            plan = client.call("hcl_create_plan", intent=intent)
            service = Service(settings)
            try:
                grant = service.grant(plan["id"])
            finally:
                service.close()
            submitted = client.call(
                "hcl_execute_plan",
                plan_id=plan["id"],
                grant_id=grant["id"],
                idempotency_key=plan["id"],
                plan_digest=plan["digest"],
            )
            job = wait_for_job(client, submitted["job_id"])
            report = client.call("hcl_export_report", job_id=submitted["job_id"])
            emit({"plan_id": plan["id"], "job": job, "report": report})
            if job["status"] != "succeeded":
                raise SystemExit(1)
        elif args.command == "plan":
            emit(client.call("hcl_create_plan", intent=load_data(settings.allowed_path(args.path))))
        elif args.command == "apply":
            plan = client.call("hcl_get_plan", plan_id=args.plan_id)
            submitted = client.call(
                "hcl_execute_plan",
                plan_id=args.plan_id,
                grant_id=args.grant,
                idempotency_key=args.key,
                plan_digest=plan["digest"],
            )
            if args.wait:
                job = wait_for_job(client, submitted["job_id"])
                emit(job)
                if job["status"] != "succeeded":
                    raise SystemExit(1)
            else:
                emit(submitted)
        else:
            methods = {
                "doctor": ("inspect_environment", {}),
                "projects": ("list_projects", {}),
                "topology": ("get_topology", {"lab_id": getattr(args, "lab_id", None)}),
                "jobs": ("list_jobs", {"lab_id": getattr(args, "lab_id", None)}),
                "job": ("get_job", {"job_id": getattr(args, "job_id", None)}),
                "cancel": ("cancel_job", {"job_id": getattr(args, "job_id", None)}),
                "recover": ("create_recovery_plan", {"job_id": getattr(args, "job_id", None)}),
                "report": ("export_report", {"job_id": getattr(args, "job_id", None)}),
                "checks": ("run_checks", {"plan_id": getattr(args, "plan_id", None)}),
            }
            method, params = methods[args.command]
            emit(client.call("hcl_" + method, **params))
    except DomainError as exc:
        emit({"error": exc.as_dict()})
        raise SystemExit(2) from exc
    except (OSError, ValueError) as exc:
        emit({"error": {"code": "LOCAL_INPUT_ERROR", "message": str(exc)}})
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
