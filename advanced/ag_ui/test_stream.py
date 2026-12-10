import json
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from advanced.ag_ui.server import build_app
from starlette.testclient import TestClient

from student_agent.resilience import ResilientGateway, RetryPolicy

CID = "CASE_001"
ROOT = Path(__file__).resolve().parents[2]
CASE = {
    "case_id": CID,
    "referenced_order_ids": ["OID"],
    "customer_message": "It was canceled.",
    "received_at": "2026-12-10T00:00:00Z",
}


class MockGateway:
    calls = 0

    async def call(self, tool_name, *, case_id, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("503 service unavailable")
        domain, data = {
            "get_order": ("order", {"order_id": "OID", "order_status": "canceled"}),
            "get_order_items": ("item", {"items": []}),
            "get_payments": (
                "payment",
                {
                    "payments": [
                        {"status": "captured", "payment_value": 42, "payment_reference": "PAY"},
                    ]
                },
            ),
            "get_policy": ("policy", {"canceled_or_unavailable_after_payment": "refund_full"}),
        }[tool_name]
        return {
            "schema_version": "day26-mcp-evidence-v1",
            "evidence_ref": f"ev_SIM_{self.calls:024d}",
            "result_hash": "sha256:" + "0" * 64,
            "domain": domain,
            "data": data,
        }

    async def list_tools(self):
        return ["get_order", "get_order_items", "get_payments", "get_policy"]


@asynccontextmanager
async def gateway(root, contracts):
    yield ResilientGateway(MockGateway(), policy=RetryPolicy(base_delay=0, jitter=0))


@pytest.fixture
def root(tmp_path):
    shutil.copytree(ROOT / "contracts", tmp_path / "contracts")
    return tmp_path


def events(client, props, messages=(), run_id="run"):
    response = client.post(
        "/run",
        json={
            "threadId": "test-thread",
            "runId": run_id,
            "messages": messages,
            "tools": [],
            "context": [],
            "state": {},
            "forwardedProps": props,
        },
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


def assert_order(stream, terminal):
    types = [event["type"] for event in stream]
    assert types[0] == "RUN_STARTED" and types[-1] == terminal
    assert sum(kind in {"RUN_FINISHED", "RUN_ERROR"} for kind in types) == 1
    tools, steps, messages = {}, set(), {}
    for event in stream:
        kind = event["type"]
        if kind.startswith("TOOL_CALL_"):
            tools.setdefault(event["toolCallId"], []).append(kind.removeprefix("TOOL_CALL_"))
        if kind == "STEP_STARTED":
            assert event["stepName"] not in steps
            steps.add(event["stepName"])
        if kind == "STEP_FINISHED":
            steps.remove(event["stepName"])
        if kind.startswith("TEXT_MESSAGE_"):
            messages.setdefault(event["messageId"], []).append(kind.removeprefix("TEXT_MESSAGE_"))
    assert all(flow == ["START", "ARGS", "END", "RESULT"] for flow in tools.values())
    assert all(flow == ["START", "CONTENT", "END"] for flow in messages.values())
    assert not steps
    return tools


def test_run_patch_and_followup(root):
    with TestClient(build_app(root, cases={CID: CASE}, gateway_factory=gateway)) as client:
        stream = events(client, {"case_id": CID})
        assert len(assert_order(stream, "RUN_FINISHED")) == 4
        assert any(e.get("name") == "mcp.retry" and e["value"]["retries"] == 1 for e in stream)
        for event in stream:
            if event["type"] == "STATE_SNAPSHOT":
                state = event["snapshot"]
            if event["type"] == "STATE_DELTA":
                for op in event["delta"]:
                    if op["op"] == "add":
                        assert op["path"] == "/timeline/-"
                        state["timeline"].append(op["value"])
                    else:
                        key = op["path"][1:]
                        assert op["op"] == "replace" and key in state
                        state[key] = op["value"]
        assert state["status"] == "done" and state["output"]["case_id"] == CID
        assert {row["event_type"] for row in state["timeline"]} >= {
            "case_received",
            "task_assigned",
            "handoff",
            "verification_completed",
            "case_finalized",
        }
        reply = events(
            client,
            {},
            [{"id": "q", "role": "user", "content": "Hoàn bao nhiêu?"}],
            run_id="followup",
        )
        assert_order(reply, "RUN_FINISHED")
        assert "42.00 BRL" in next(e["delta"] for e in reply if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert (root / "traces" / "agui-trace.jsonl").exists()
    assert not (root / "traces" / "trace.jsonl").exists()


def test_solver_exception_ends_stream(root):
    async def broken(case, gateway, trace):
        trace.emit(case_id=CID, actor="coordinator", event_type="task_assigned", target="test")
        raise NotImplementedError("private detail")

    with TestClient(
        build_app(root, cases={CID: CASE}, gateway_factory=gateway, solver=broken)
    ) as client:
        stream = events(client, {"case_id": CID})
    assert_order(stream, "RUN_ERROR")
    assert "private detail" not in stream[-1]["message"]
