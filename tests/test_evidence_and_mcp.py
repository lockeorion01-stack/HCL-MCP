import asyncio
import sys

from mcp import Client
from mcp.client.stdio import StdioServerParameters

from hcl_mcp import __version__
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
            assert len(tools) == 25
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


def test_offline_command_reference_without_worker(tmp_path):
    class NoWorker:
        def call(self, method, **params):
            raise AssertionError(f"Offline reference called the worker: {method}")

    async def scenario():
        app = create_server(Settings(tmp_path), client=NoWorker())
        async with Client(app) as client:
            tool = next(
                tool
                for tool in (await client.list_tools()).tools
                if tool.name == "hcl_search_commands"
            )
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.open_world_hint is False

            async def lookup(**params):
                result = await client.call_tool(tool.name, {"params": params})
                assert not result.is_error
                return result.structured_content

            vlan = await lookup(query="交换机互联要放行 VLAN 20 和 30", limit=1)
            entry = vlan["items"][0]
            assert entry["id"] == "trunk"
            assert entry["automation"] == "plan_template"
            assert any(c["syntax"].startswith("port trunk permit vlan ") for c in entry["commands"])
            assert "devices[].ports[].allowed_vlans" in entry["intent_fields"]
            assert entry["sources"][0]["scope"]
            assert "keywords" not in entry
            assert vlan["hcl_image_compatibility"] == "unverified"

            dhcp = (await lookup(query="怎么给客户端自动分配IP？"))["items"][0]
            assert dhcp["id"] == "dhcp_server"
            assert dhcp["automation"] == "reference_only"
            assert dhcp["intent_fields"] == []

            link_type = await lookup(query="PORT LINK-TYPE")
            assert {entry["id"] for entry in link_type["items"]} == {"access", "trunk", "hybrid"}

            missing = await lookup(query="VXLAN EVPN")
            assert (missing["match_status"], missing["total"], missing["items"]) == (
                "not_covered",
                0,
                [],
            )
            page = await lookup(query="", limit=1)
            following = await lookup(query="", limit=1, offset=page["next_offset"])
            assert following["total"] == page["total"]
            assert following["items"][0]["id"] != page["items"][0]["id"]
            bad = await client.call_tool(tool.name, {"params": {"query": "ospf", "limit": 11}})
            assert bad.is_error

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
    # The Windows SDK owns a kill-on-close Job Object. Prepare a durable worker
    # from the trusted operator process before attaching client-owned facades.
    worker = WorkerClient(settings)
    worker.ensure()
    worker_pid = worker._exchange("hcl_inspect_environment", {})["worker_pid"]

    async def scenario():
        async with Client(transport) as first, Client(transport) as second:
            responses = await asyncio.gather(
                *[
                    client.call_tool("hcl_inspect_environment", {"params": {}})
                    for client in (first, second)
                ]
            )
            assert all(not r.is_error for r in responses)
            reference = await first.call_tool(
                "hcl_search_commands", {"params": {"query": "IP ROUTE-STATIC", "limit": 1}}
            )
            assert not reference.is_error
            entry = reference.structured_content["items"][0]
            assert entry["commands"][0]["syntax"].startswith("ip route-static ")
            result = await first.call_tool("hcl_get_topology", {"params": {"lab_id": "test-lab"}})
            assert result.structured_content["lab"]["id"] == "test-lab"
            templates = await second.list_resource_templates()
            assert len(templates.resource_templates) == 2

    try:
        asyncio.run(scenario())
        info = worker._exchange("hcl_inspect_environment", {})
        assert info["version"] == __version__
        assert info["worker_pid"] == worker_pid
    finally:
        WorkerClient(settings).stop()
