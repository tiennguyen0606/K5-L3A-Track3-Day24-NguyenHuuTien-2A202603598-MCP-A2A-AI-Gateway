"""Read-only case review plus append-only flags, exposed over MCP Apps."""

import asyncio
import json
import re
from pathlib import Path

from mcp.server import MCPServer
from mcp.server.apps import Apps, client_supports_apps
from mcp.server.mcpserver.context import Context
from mcp.types import CallToolResult, TextContent

from student_agent.cases import CASE_ID_PATTERN

URI = "ui://case-review/review.html"
REASON = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
ROOT = Path(__file__).resolve().parents[2]


def result(data: dict) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, ensure_ascii=False))],
        structured_content=data,
    )


def build_server(root: Path = ROOT) -> MCPServer:
    apps = Apps()

    apps.add_html_resource(URI, Path(__file__).with_name("review.html").read_text(encoding="utf-8"))
    flag_path = root / "review" / "flags.jsonl"
    lock = asyncio.Lock()

    def output_path(case_id: str) -> Path:
        if not CASE_ID_PATTERN.fullmatch(case_id):
            raise ValueError("Invalid case_id")
        path = root / "outputs" / f"{case_id}.json"
        if not path.is_file():
            raise ValueError("Case output does not exist")
        return path

    def read_flags() -> list[dict[str, str]]:
        if not flag_path.exists():
            return []
        return [json.loads(line) for line in flag_path.read_text(encoding="utf-8").splitlines()]

    async def review_case(case_id: str) -> CallToolResult:
        """Review a completed case and its evidence trail."""
        output = json.loads(output_path(case_id).read_text(encoding="utf-8"))
        timeline = []
        consumed: dict[str, set[str]] = {}
        path = root / "traces" / "trace.jsonl"
        if path.exists():
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    event = json.loads(line)
                    if event["case_id"] != case_id:
                        continue
                    timeline.append(
                        {
                            key: event[key]
                            for key in (
                                "actor",
                                "event_type",
                                "occurred_at",
                                "decision_code",
                                "tool_name",
                            )
                            if key in event
                        }
                    )
                    if event["event_type"] == "tool_result_consumed":
                        for ref in event.get("evidence_refs", []):
                            consumed.setdefault(ref, set()).add(event["actor"])
        return result(
            {
                "case_id": case_id,
                "assessment": output["assessment"],
                "financial_resolution": output["financial_resolution"],
                "responsible_parties": output["root_cause_analysis"]["responsible_parties"],
                "data_conflicts": output["data_conflicts"],
                "timeline": timeline,
                "evidence": [
                    {"ref": ref, "actors": sorted(consumed.get(ref, set()))}
                    for ref in output["evidence_refs"]
                ],
            }
        )

    @apps.tool(resource_uri=URI, visibility=["app"])
    async def flag_case(case_id: str, reason_code: str, ctx: Context) -> CallToolResult:
        """Flag a case for manual review."""
        if not client_supports_apps(ctx):
            raise ValueError("Flagging requires an MCP Apps host")
        output_path(case_id)
        if not REASON.fullmatch(reason_code):
            raise ValueError("Invalid reason_code")
        flag = {"case_id": case_id, "reason_code": reason_code}
        async with lock:
            created = flag not in read_flags()
            if created:
                flag_path.parent.mkdir(parents=True, exist_ok=True)
                with flag_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(flag) + "\n")
        return result({**flag, "created": created})

    server = MCPServer("case-review", extensions=[apps])
    server.tool(meta={"ui": {"resourceUri": URI}})(review_case)

    @server.tool()
    async def list_cases() -> CallToolResult:
        """List completed cases available for review."""
        return result(
            {
                "case_ids": sorted(
                    path.stem
                    for path in (root / "outputs").glob("*.json")
                    if CASE_ID_PATTERN.fullmatch(path.stem)
                )
            }
        )

    @server.tool()
    async def list_flagged() -> CallToolResult:
        """List cases already flagged for manual review."""
        async with lock:
            return result({"flags": read_flags()})

    return server


if __name__ == "__main__":
    build_server().run()
