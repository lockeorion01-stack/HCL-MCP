import asyncio
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from hcl_mcp.config import Settings
from hcl_mcp.server import create_server
from hcl_mcp.storage import Store
from hcl_mcp.worker import WorkerClient
from tests.conftest import execute


def test_encrypted_evidence_is_redacted_and_paginated(service):
    ref = service.evidence.add(
        "test-lab", "sample", "version 7\npassword simple secret123\nnormal line\n"
    )
    blob = (service.settings.home / "evidence" / f"{ref}.bin").read_bytes()
    assert b"secret123" not in blob
    page = service.get_evidence(ref, limit=1000)
    assert "secret123" not in page["content"]
    assert "normal line" in page["content"]
    assert service.get_evidence(ref, limit=8)["next_offset"] == 8


def test_report_contains_scope_and_evidence(service, intent):
    from pathlib import Path

    job = execute(service, service.create_plan(intent))
    report = service.export_report(job["id"])
    text = Path(report["markdown_path"]).read_text(encoding="utf-8")
    assert "simulator" in text or "Demo" in text
    assert job["evidence_refs"][0] in text


def test_mcp_schema_and_errors_in_process(service):
    class LocalClient:
        def call(self, method, **params):
            return service.dispatch(method, params)

    async def scenario():
        app = create_server(service.settings, client=LocalClient())
        async with Client(app) as client:
            tools = (await client.list_tools()).tools
            assert len(tools) == 16
            assert all(t.output_schema is not None for t in tools)
            assert not any("grant" in t.name or "shell" in t.name for t in tools)
            result = await client.call_tool("hcl_get_topology", {"params": {"lab_id": "test-lab"}})
            assert not result.is_error
            assert result.structured_content["lab"]["id"] == "test-lab"
            bad = await client.call_tool("hcl_get_topology", {"params": {"lab_id": "missing"}})
            assert bad.is_error
            invalid = await client.call_tool("hcl_get_job", {"params": {"job_id": "../escape"}})
            assert invalid.is_error

    asyncio.run(scenario())


def test_real_stdio_and_shared_worker(service, tmp_path):
    settings = Settings(tmp_path / "ipc-state", (tmp_path,))
    settings.initialize()
    store = Store(settings.home)
    lab = service.store.get("lab", "test-lab")
    store.put("lab", lab["id"], lab, lab["id"])
    transport = StdioServerParameters(
        command=sys.executable, args=["-m", "hcl_mcp", "--home", str(settings.home), "server"]
    )

    async def scenario():
        async with Client(transport) as first, Client(transport) as second:
            responses = await asyncio.gather(
                *[
                    client.call_tool("hcl_inspect_environment", {"params": {}})
                    for client in (first, second)
                ]
            )
            assert all(not r.is_error for r in responses)
            result = await first.call_tool("hcl_get_topology", {"params": {"lab_id": "test-lab"}})
            assert result.structured_content["lab"]["id"] == "test-lab"
            templates = await second.list_resource_templates()
            assert len(templates.resource_templates) == 2

    try:
        asyncio.run(scenario())
        assert WorkerClient(settings).call("hcl_inspect_environment")["version"] == "0.1.2"
    finally:
        WorkerClient(settings).stop()
