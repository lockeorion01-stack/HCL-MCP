import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from filelock import FileLock
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from hcl_mcp.config import Settings
from hcl_mcp.service import Service
from hcl_mcp.worker import WorkerClient


def stop_worker(settings):
    client = WorkerClient(settings)
    try:
        client.stop()
    except (OSError, EOFError):
        pass
    with FileLock(str(settings.home / "worker.lock"), timeout=10):
        pass


def kill_owned_tree(process, state_dir):
    import psutil

    try:
        parent = psutil.Process(process.pid)
        candidates = [*parent.children(recursive=True), parent]
    except psutil.NoSuchProcess:
        return
    for child in candidates:
        try:
            # Windows can add a system conhost child. Do not touch processes
            # that do not carry this fixture's exact state argument.
            if str(state_dir) in child.cmdline():
                child.kill()
        except psutil.NoSuchProcess:
            pass
    process.wait(timeout=10)


def test_cli_registration_authorization_run_and_pagination(tmp_path):
    root = tmp_path / "实验"
    root.mkdir()
    runs = root / "runs"
    runs.mkdir()
    settings = Settings(tmp_path / "state", (root,))
    settings.initialize()
    profile = root / "runtime.json"
    profile.write_text(
        json.dumps({"id": "cli-test", "driver": "test", "run_root": str(runs)}), encoding="utf-8"
    )

    def cli(*args):
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-X",
                "utf8",
                "-m",
                "hcl_mcp",
                "--home",
                str(settings.home),
                *args,
            ],
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return json.loads(result.stdout)

    try:
        assert cli("lab-runtime", "register", str(profile))["driver"] == "test"
        assert cli("lab-runtime", "inspect", "cli-test")["hcl_runtime_verified"] is False
        preview = cli("lab-run", "preview", "--profile", "cli-test")
        policy = cli("lab-run", "authorize", "--profile", "cli-test", "--allow-test-driver")
        run = cli(
            "lab-run",
            "submit",
            "--profile",
            "cli-test",
            "--digest",
            preview["request_digest"],
            "--policy",
            policy["id"],
            "--key",
            "cli-request",
            "--wait",
        )
        assert run["status"] == "succeeded"
        assert run["test_observations_only"]
        assert run["checks_total"] == 36
        assert Path(run["report"]["json_path"]).is_file()
        page = cli("lab-run", "status", run["id"], "--offset", "25", "--limit", "25")
        assert len(page["checks"]) == 11
    finally:
        stop_worker(settings)


def test_real_mcp_lab_run_survives_client_exit_and_requires_local_policy(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    settings = Settings(tmp_path / "state", (tmp_path,))
    settings.initialize()
    service = Service(settings)
    try:
        service.lab_runs.register_profile(
            {"id": "mcp-test", "driver": "test", "run_root": str(root)}
        )
        policy = service.lab_runs.authorize({"profile_id": "mcp-test"}, allow_test_driver=True)
    finally:
        service.close()
    # Keep the durable worker outside the MCP client's Windows kill-on-close job.
    worker = WorkerClient(settings)
    worker.ensure()
    worker_pid = worker._exchange("hcl_inspect_environment", {})["worker_pid"]
    transport = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-X", "utf8", "-m", "hcl_mcp", "--home", str(settings.home), "server"],
    )

    async def scenario():
        async with Client(transport) as client:
            names = {tool.name for tool in (await client.list_tools()).tools}
            assert len(names) == 24
            assert {
                "hcl_preview_lab_run",
                "hcl_submit_lab_run",
                "hcl_get_lab_run",
                "hcl_cancel_lab_run",
            } <= names
            assert not any("authorize" in name or "register_profile" in name for name in names)
            result = await client.call_tool(
                "hcl_preview_lab_run", {"params": {"profile_id": "mcp-test"}}
            )
            assert not result.is_error
            preview = result.structured_content
            arguments = {
                "profile_id": "mcp-test",
                "request_digest": preview["request_digest"],
                "policy_id": "policy-" + "0" * 32,
                "idempotency_key": "mcp-request",
            }
            denied = await client.call_tool("hcl_submit_lab_run", {"params": arguments})
            assert denied.is_error
            assert "POLICY_REQUIRED" in str(denied)
            arguments["policy_id"] = policy["id"]
            submitted = await client.call_tool("hcl_submit_lab_run", {"params": arguments})
            assert not submitted.is_error
            return submitted.structured_content["run_id"]

    try:
        run_id = asyncio.run(scenario())
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            run = worker._exchange("hcl_get_lab_run", {"run_id": run_id, "limit": 100})
            if run["status"] in ("succeeded", "failed", "needs_attention", "cancelled"):
                break
            time.sleep(0.02)
        assert run["status"] == "succeeded", run.get("error")
        assert run["hcl_runtime_verified"] is False
        assert worker._exchange("hcl_inspect_environment", {})["worker_pid"] == worker_pid
    finally:
        stop_worker(settings)


def test_worker_crash_quarantines_inflight_action_without_replay(tmp_path):
    root = tmp_path / "runs"
    root.mkdir()
    marker = tmp_path / "started.txt"
    settings = Settings(tmp_path / "state", (tmp_path,))
    settings.initialize()
    local = Service(settings)
    try:
        local.lab_runs.register_profile(
            {"id": "crash-test", "driver": "test", "run_root": str(root)}
        )
        preview = local.lab_runs.preview({"profile_id": "crash-test"})
        policy = local.lab_runs.authorize({"profile_id": "crash-test"}, allow_test_driver=True)
    finally:
        local.close()
    script = """import sys,time
from pathlib import Path
import hcl_mcp.lab_runs as runs
from hcl_mcp.hcl_runtime import TestRuntimeDriver
from hcl_mcp.config import Settings
from hcl_mcp.worker import serve
class Blocking(TestRuntimeDriver):
    def start_devices(self):
        super().start_devices()
        Path(sys.argv[2]).write_text('one synthetic start',encoding='utf-8')
        while True: time.sleep(.05)
runs.TestRuntimeDriver=Blocking
serve(Settings.load(sys.argv[1]))
"""
    worker = WorkerClient(settings)
    process = subprocess.Popen(
        [sys.executable, "-I", "-X", "utf8", "-c", script, str(settings.home), str(marker)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    try:
        deadline = time.monotonic() + 10
        while True:
            try:
                worker._exchange("hcl_inspect_environment", {})
                break
            except (OSError, EOFError):
                assert process.poll() is None
                assert time.monotonic() < deadline
                time.sleep(0.03)
        submitted = worker._exchange(
            "hcl_submit_lab_run",
            {
                "profile_id": "crash-test",
                "request_digest": preview["request_digest"],
                "policy_id": policy["id"],
                "idempotency_key": "crash",
            },
        )
        while not marker.exists():
            assert time.monotonic() < deadline
            time.sleep(0.03)
        # Kill only processes launched by this fixture and carrying its exact state argument.
        kill_owned_tree(process, settings.home)
        worker.ensure()
        run = worker._exchange("hcl_get_lab_run", {"run_id": submitted["run_id"], "limit": 100})
        assert run["status"] == "needs_attention"
        assert run["error"]["code"] == "RUN_INTERRUPTED"
        assert run["actions"][-1]["phase"] == "start"
        assert run["actions"][-1]["status"] == "unknown"
        assert marker.read_text(encoding="utf-8") == "one synthetic start"
        local = Service(settings)
        try:
            assert local.lab_runs.release(run["id"])["released"]
        finally:
            local.close()
    finally:
        if process.poll() is None:
            kill_owned_tree(process, settings.home)
        stop_worker(settings)
