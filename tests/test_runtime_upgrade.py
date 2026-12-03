import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from filelock import FileLock
from mcp import Client
from mcp.client.stdio import StdioServerParameters

from hcl_mcp import __version__
from hcl_mcp.config import Settings
from hcl_mcp.errors import DomainError
from hcl_mcp.worker import WorkerClient

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("hcl_dsh_maintenance", ROOT / "dsh/maintenance.py")
maintenance = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(maintenance)


@pytest.fixture
def old_worker(tmp_path):
    settings = Settings(tmp_path / "旧版 state", (tmp_path,))
    settings.initialize()
    # Exercise the deployed IPC contract with a worker that reports the old version.
    script = (
        "import sys,hcl_mcp; hcl_mcp.__version__='0.1.2'; "
        "from hcl_mcp.worker import serve; from hcl_mcp.config import Settings; "
        "serve(Settings.load(sys.argv[1]))"
    )
    process = subprocess.Popen(
        [sys.executable, "-I", "-c", script, str(settings.home)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
    )
    client = WorkerClient(settings)
    try:
        deadline = time.monotonic() + 10
        while True:
            if process.poll() is not None:
                raise AssertionError(process.stderr.read().decode(errors="replace"))
            try:
                info = client._exchange("hcl_inspect_environment", {})
                assert info["version"] == "0.1.2"
                break
            except (OSError, EOFError):
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
        yield settings, process
    finally:
        if process.poll() is None:
            try:
                maintenance.maintain(settings.home, "stop", timeout=10)
            finally:
                process.wait(timeout=15)
        process.stderr.close()


def test_maintenance_does_not_initialize_absent_state(tmp_path):
    home = tmp_path / "missing"
    assert maintenance.maintain(home, "inspect")["status"] == "not_running"
    assert maintenance.maintain(home, "stop")["status"] == "not_running"
    assert not home.exists()


def test_old_worker_is_inspected_and_fully_stopped(old_worker):
    settings, process = old_worker
    settings_before = (settings.home / "settings.json").read_bytes()
    key_before = (settings.home / "ipc.key").read_bytes()
    inspected = maintenance.maintain(settings.home, "inspect")
    assert inspected["worker"]["version"] == "0.1.2"
    assert inspected["status"] == "running"
    result = maintenance.maintain(settings.home, "stop", timeout=10)
    assert result["status"] == "stopped"
    assert result["shutdown_confirmed"] is True
    assert process.wait(timeout=10) == 0
    assert maintenance.maintain(settings.home, "stop")["status"] == "not_running"
    assert (settings.home / "settings.json").read_bytes() == settings_before
    assert (settings.home / "ipc.key").read_bytes() == key_before


def test_wrong_ipc_key_does_not_stop_worker(old_worker):
    settings, process = old_worker
    key_path = settings.home / "ipc.key"
    key = key_path.read_bytes()
    try:
        key_path.write_bytes(b"x" * 32)
        with pytest.raises(maintenance.MaintenanceError, match="rejected") as error:
            maintenance.maintain(settings.home, "stop")
        assert error.value.code == "WORKER_AUTH_FAILED"
        assert process.poll() is None
    finally:
        key_path.write_bytes(key)


def test_stop_does_not_report_success_while_worker_lock_is_held(tmp_path, monkeypatch):
    (tmp_path / "ipc.key").write_bytes(b"x" * 32)
    monkeypatch.setattr(maintenance, "exchange", lambda *args: {"version": "0.1.2"})
    with FileLock(str(tmp_path / "worker.lock")):
        with pytest.raises(maintenance.MaintenanceError) as error:
            maintenance.maintain(tmp_path, "stop", timeout=0.05)
    assert error.value.code == "WORKER_STOP_TIMEOUT"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
@pytest.mark.parametrize(
    "use_override",
    [True, pytest.param(False, marks=pytest.mark.skipif(os.name != "nt", reason="Windows cache"))],
)
def test_launcher_can_stop_old_worker_using_python_without_application(
    old_worker, tmp_path, use_override
):
    settings, process = old_worker
    environment = tmp_path / "runtimes" / "python-envs" / ("a" * 24)
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(environment)],
        check=True,
        capture_output=True,
        timeout=30,
    )
    if os.name == "nt":
        python = environment / "Scripts/python.exe"
        site = environment / "Lib/site-packages/hcl_mcp"
    else:
        python = environment / "bin/python"
        site = environment / f"lib/python{sys.version_info.major}.{sys.version_info.minor}"
        site /= "site-packages/hcl_mcp"
    site.mkdir(parents=True)
    (site / "__init__.py").write_text('__version__ = "0.1.2"\n', encoding="utf-8")
    marker = environment / "hcl-runtime-ready.json"
    marker.write_text("{broken", encoding="utf-8")
    roots_before = (settings.home / "settings.json").read_bytes()
    # A normal prepare would reject this old application before reaching stop.
    completed = subprocess.run(
        [
            "node",
            str(ROOT / "dsh/launcher.mjs"),
            *(["--python", str(python)] if use_override else []),
            "--state-dir",
            str(settings.home),
            "--runtime-dir",
            str(tmp_path / "runtimes"),
            "--project-root",
            str(environment),
            "--no-auto-setup",
            "--cli",
            "stop",
        ],
        check=True,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        env={**os.environ, "HCL_MCP_DSH_OPTIONS": "{}"},
    )
    result = json.loads(completed.stdout)
    assert result["status"] == "stopped"
    assert result["shutdown_confirmed"] is True
    assert result["worker"]["version"] == "0.1.2"
    assert result["state_dir"] == str(settings.home)
    assert process.wait(timeout=10) == 0
    assert marker.read_text(encoding="utf-8") == "{broken"
    assert (settings.home / "settings.json").read_bytes() == roots_before
    assert "Preparing Python" not in completed.stderr


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object restriction")
def test_restricted_host_never_falls_back_to_a_client_owned_worker(tmp_path, monkeypatch):
    settings = Settings(tmp_path, (tmp_path,))
    settings.initialize()
    attempts = []

    def offline(*args, **kwargs):
        raise FileNotFoundError("No existing worker")

    def denied(*args, **kwargs):
        attempts.append(kwargs["creationflags"])
        raise PermissionError(13, "Job Object forbids breakaway", None, 5)

    monkeypatch.setattr(WorkerClient, "_exchange", offline)
    monkeypatch.setattr("hcl_mcp.worker.subprocess.Popen", denied)
    with pytest.raises(DomainError) as error:
        WorkerClient(settings).ensure()
    assert error.value.code == "WORKER_DETACH_UNAVAILABLE"
    assert len(attempts) == 1
    assert attempts[0] & subprocess.CREATE_BREAKAWAY_FROM_JOB


@pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")
def test_old_worker_upgrade_requires_stop_then_new_mcp_discovers_reference(old_worker, tmp_path):
    settings, old_process = old_worker
    arguments = [
        str(ROOT / "dsh/launcher.mjs"),
        "--state-dir",
        str(settings.home),
        "--runtime-dir",
        str(tmp_path / "runtime"),
        "--python",
        sys.executable,
        "--no-seed-demo",
    ]
    environment = {**os.environ, "HCL_MCP_DSH_OPTIONS": "{}", "PYTHONUTF8": "1"}

    def cli(*args, check=True):
        return subprocess.run(
            ["node", *arguments, *args],
            env=environment,
            check=check,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
        )

    mismatch = cli("--prepare", check=False)
    assert mismatch.returncode != 0
    assert "WORKER_VERSION_MISMATCH" in mismatch.stderr
    assert old_process.poll() is None
    assert json.loads(cli("--cli", "stop").stdout)["shutdown_confirmed"] is True
    assert old_process.wait(timeout=10) == 0
    # Prepare outside the MCP client's kill-on-close Windows Job Object.
    assert json.loads(cli("--prepare").stdout)["version"] == __version__
    new_worker_pid = maintenance.maintain(settings.home, "inspect")["worker"]["worker_pid"]

    async def scenario():
        transport = StdioServerParameters(command="node", args=arguments, env=environment)
        async with Client(transport) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 25
            assert "hcl_search_commands" in {tool.name for tool in tools}
            reference = await client.call_tool(
                "hcl_search_commands", {"params": {"query": "Trunk 放行 VLAN", "limit": 1}}
            )
            assert not reference.is_error
            assert reference.structured_content["items"][0]["id"] == "trunk"
            inspected = await client.call_tool("hcl_inspect_environment", {"params": {}})
            assert not inspected.is_error
            worker = inspected.structured_content
            assert worker["version"] == __version__
            assert worker["worker_pid"] == new_worker_pid
            assert Path(worker["python_executable"]).is_file()

    try:
        asyncio.run(scenario())
        report = json.loads(cli("--diagnose").stdout)
        assert report["alignment"] == "aligned", json.dumps(report, ensure_ascii=False, indent=2)
        assert report["python"]["command_reference"]["available"] is True
        assert report["worker"]["version"] == __version__
        assert report["worker"]["worker_pid"] == new_worker_pid
        assert report["worker"]["stateDir"] == str(settings.home)
    finally:
        maintenance.maintain(settings.home, "stop", timeout=10)
