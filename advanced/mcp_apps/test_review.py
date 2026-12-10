import asyncio
import json

from advanced.mcp_apps.server import URI, build_server
from mcp import Client
from mcp.client.extension import advertise
from mcp.server.apps import APP_MIME_TYPE, EXTENSION_ID

CID = "CASE_001"
REF = "ev_MOCK_" + "a" * 24
UNLINKED = "ev_MOCK_" + "b" * 24


def test_review_and_flags(tmp_path):
    outputs = tmp_path / "outputs"
    outputs.mkdir()
    output = {
        "assessment": {"primary_issue": "insufficient_evidence"},
        "financial_resolution": {"recommended_refund_brl": 0},
        "root_cause_analysis": {"responsible_parties": []},
        "data_conflicts": [],
        "evidence_refs": [REF, UNLINKED],
    }
    (outputs / f"{CID}.json").write_text(json.dumps(output), encoding="utf-8")
    traces = tmp_path / "traces"
    traces.mkdir()
    (traces / "trace.jsonl").write_text(
        json.dumps(
            {
                "case_id": CID,
                "actor": "order-agent",
                "event_type": "tool_result_consumed",
                "occurred_at": "2026-12-10T00:00:00Z",
                "evidence_refs": [REF],
            }
        ),
        encoding="utf-8",
    )

    async def check():
        apps = advertise(EXTENSION_ID, {"mimeTypes": [APP_MIME_TYPE]})
        async with Client(build_server(tmp_path), extensions=[apps]) as client:
            tools = {tool.name: tool for tool in (await client.list_tools()).tools}
            assert tools["review_case"].meta["ui"]["resourceUri"] == URI
            assert tools["flag_case"].meta["ui"]["visibility"] == ["app"]
            body = (await client.read_resource(URI)).contents[0]
            assert body.mime_type == "text/html;profile=mcp-app"
            assert "ui/initialize" in body.text
            cases = await client.call_tool("list_cases", {})
            assert cases.structured_content == {"case_ids": [CID]}
            result = await client.call_tool("review_case", {"case_id": CID})
            assert result.content
            assert result.structured_content["evidence"] == [
                {"ref": REF, "actors": ["order-agent"]},
                {"ref": UNLINKED, "actors": []},
            ]
            invalid = await client.call_tool("review_case", {"case_id": "../secrets"})
            assert invalid.is_error
            args = {"case_id": CID, "reason_code": "EVIDENCE_GAP"}
            first = await client.call_tool("flag_case", args)
            second = await client.call_tool("flag_case", args)
            assert first.structured_content["created"] is True
            assert second.structured_content["created"] is False
            flags = await client.call_tool("list_flagged", {})
            assert flags.structured_content["flags"] == [args]
            bad_reason = await client.call_tool("flag_case", {**args, "reason_code": "invalid"})
            assert bad_reason.is_error

        async with Client(build_server(tmp_path)) as client:
            tools = {tool.name for tool in (await client.list_tools()).tools}
            assert "review_case" in tools
            assert (await client.call_tool("review_case", {"case_id": CID})).content
            assert (await client.call_tool("flag_case", args)).is_error

    asyncio.run(check())
    assert len((tmp_path / "review" / "flags.jsonl").read_text(encoding="utf-8").splitlines()) == 1
    assert json.loads((outputs / f"{CID}.json").read_text(encoding="utf-8")) == output
