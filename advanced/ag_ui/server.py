"""AG-UI adapter for the lab workflow and evidence-grounded follow-up."""

import asyncio
import json
import re
import unicodedata
from collections import OrderedDict
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from uuid import uuid4

from ag_ui import core
from ag_ui.encoder import EventEncoder
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Route

from student_agent.cases import load_case_set
from student_agent.config import Settings
from student_agent.contracts import Contracts
from student_agent.mcp_gateway import connect_gateway
from student_agent.resilience import ResilientGateway
from student_agent.trace import TraceWriter
from student_agent.workflow import solve_case

ROOT = Path(__file__).resolve().parents[2]
IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


@asynccontextmanager
async def evidence(root, contracts):
    settings = Settings.load(root)
    async with connect_gateway(settings.mcp_endpoint, settings.team_api_key, contracts) as gateway:
        yield ResilientGateway(gateway)


class ObservingGateway:
    def __init__(self, gateway, send):
        self.gateway = gateway
        self.send = send

    async def call(self, tool_name, *, case_id, **args):
        call_id = uuid4().hex
        retries_before = self.gateway.stats.retries
        self.send(core.ToolCallStartEvent(tool_call_id=call_id, tool_call_name=tool_name))
        safe_args = {"case_id": case_id}
        if "topic" in args:
            safe_args["topic"] = args["topic"]
        self.send(core.ToolCallArgsEvent(tool_call_id=call_id, delta=json.dumps(safe_args)))
        summary = {"error": "MCP call failed"}
        try:
            result = await self.gateway.call(tool_name, case_id=case_id, **args)
            summary = {
                "evidence_ref": result["evidence_ref"],
                "domain": result["domain"],
                "found": result["data"].get("found", True),
            }
            return result
        finally:
            self.send(core.ToolCallEndEvent(tool_call_id=call_id))
            self.send(
                core.ToolCallResultEvent(
                    message_id=uuid4().hex,
                    tool_call_id=call_id,
                    content=json.dumps(summary),
                    role="tool",
                )
            )
            retries = self.gateway.stats.retries - retries_before
            if retries:
                self.send(
                    core.CustomEvent(
                        name="mcp.retry",
                        value={"tool": tool_name, "retries": retries},
                    )
                )


class ObservingTrace:
    def __init__(self, writer, send):
        self.writer = writer
        self.send = send
        self.steps = {}

    def emit(self, **fields):
        event = self.writer.emit(**fields)
        kind = event["event_type"]
        if kind == "task_assigned":
            name = f"{event['target']}/{event['decision_code']}/{event['event_id']}"
            self.steps[event["target"]] = name
            self.send(core.StepStartedEvent(step_name=name))
        self.send(
            core.StateDeltaEvent(
                delta=[
                    {"op": "add", "path": "/timeline/-", "value": event},
                ]
            )
        )
        if kind == "handoff" and event["actor"] in self.steps:
            self.send(core.StepFinishedEvent(step_name=self.steps.pop(event["actor"])))
        return event

    def close(self):
        for name in self.steps.values():
            self.send(core.StepFinishedEvent(step_name=name))
        self.steps.clear()


def message(send, content):
    mid = uuid4().hex
    send(core.TextMessageStartEvent(message_id=mid, role="assistant"))
    send(core.TextMessageContentEvent(message_id=mid, delta=content))
    send(core.TextMessageEndEvent(message_id=mid))


def answer(output, question):
    normalized = unicodedata.normalize("NFD", question.casefold()).replace("đ", "d")
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    if any(word in normalized for word in ("bang chung", "evidence", "ref nao")):
        refs = ", ".join(output["evidence_refs"])
        return f"Bằng chứng: {refs}" if refs else "Hồ sơ chưa có bằng chứng."
    if any(word in normalized for word in ("trach nhiem", "responsib", "liable")):
        parties = output["root_cause_analysis"]["responsible_parties"]
        names = [
            p["party_type"] + (f" ({p['party_id']})" if p["party_id"] else "") for p in parties
        ]
        return "Bên chịu trách nhiệm: " + (", ".join(names) or "chưa xác định")
    if any(word in normalized for word in ("hoan", "tien", "refund", "amount")):
        amount = output["financial_resolution"]["recommended_refund_brl"]
        return f"Hoàn đề xuất: {amount:.2f} BRL."
    assessment = output["assessment"]
    return f"Kết luận: {assessment['primary_issue']} · {assessment['case_status']}."


def build_app(root=ROOT, *, gateway_factory=evidence, solver=solve_case, cases=None):
    contracts = Contracts(root / "contracts" / "schemas")
    cases = cases if cases is not None else load_case_set(root).cases
    completed = OrderedDict()
    active = set()
    writer = TraceWriter(root / "traces" / "agui-trace.jsonl", contracts)

    async def home(request):
        return HTMLResponse(Path(__file__).with_name("index.html").read_text(encoding="utf-8"))

    async def list_cases(request):
        return JSONResponse(sorted(cases))

    async def run(request):
        try:
            value = core.RunAgentInput.model_validate(await request.json())
        except (ValueError, ValidationError):
            return JSONResponse({"error": "RunAgentInput không hợp lệ."}, status_code=400)
        thread, run_id = value.thread_id, value.run_id
        if not IDENTIFIER.fullmatch(thread) or not IDENTIFIER.fullmatch(run_id):
            return JSONResponse({"error": "Mã phiên không hợp lệ."}, status_code=400)
        props = value.forwarded_props
        cid = props.get("case_id") if isinstance(props, dict) else None
        question = next(
            (m.content for m in reversed(value.messages) if m.role == "user"),
            None,
        )
        if cid is not None and (not isinstance(cid, str) or cid not in cases):
            return JSONResponse({"error": "Không tìm thấy case."}, status_code=404)
        if thread in active:
            return JSONResponse({"error": "Phiên đang chạy."}, status_code=409)
        if cid is None and (
            thread not in completed
            or not isinstance(question, str)
            or not question.strip()
            or len(question) > 1000
        ):
            return JSONResponse(
                {"error": "Cần kết quả điều tra và câu hỏi hợp lệ."}, status_code=400
            )
        previous = completed.get(thread)

        async def stream():
            if thread in active:
                encoder = EventEncoder()
                yield encoder.encode(core.RunStartedEvent(thread_id=thread, run_id=run_id))
                yield encoder.encode(core.RunErrorEvent(message="Phiên đang chạy.", code="BUSY"))
                return
            active.add(thread)
            if cid is not None:
                completed.pop(thread, None)
            queue = asyncio.Queue()
            send = queue.put_nowait
            encoder = EventEncoder()

            async def produce():
                send(core.RunStartedEvent(thread_id=thread, run_id=run_id))
                trace = ObservingTrace(writer, send)
                try:
                    if cid is None:
                        message(send, answer(previous, question))
                    else:
                        send(
                            core.StateSnapshotEvent(
                                snapshot={
                                    "status": "running",
                                    "timeline": [],
                                    "output": None,
                                }
                            )
                        )
                        trace.emit(case_id=cid, event_type="case_received", actor="coordinator")
                        async with gateway_factory(root, contracts) as gateway:
                            output = await solver(
                                cases[cid], ObservingGateway(gateway, send), trace
                            )
                        contracts.validate_output(output, "AG-UI workflow output")
                        if output["case_id"] != cid:
                            raise ValueError("Workflow returned a different case")
                        trace.emit(case_id=cid, event_type="case_finalized", actor="coordinator")
                        send(
                            core.StateDeltaEvent(
                                delta=[
                                    {"op": "replace", "path": "/output", "value": output},
                                    {"op": "replace", "path": "/status", "value": "done"},
                                ]
                            )
                        )
                        message(
                            send, answer(output, "kết luận") + " " + answer(output, "hoàn tiền")
                        )
                        completed[thread] = output
                        completed.move_to_end(thread)
                        if len(completed) > 128:
                            completed.popitem(last=False)
                    send(core.RunFinishedEvent(thread_id=thread, run_id=run_id))
                except Exception:
                    trace.close()
                    send(
                        core.RunErrorEvent(
                            message="Điều tra thất bại. Hãy kiểm tra MCP Gateway và thử lại.",
                            code="WORKFLOW_FAILED",
                        )
                    )
                finally:
                    send(None)

            task = asyncio.create_task(produce())
            try:
                while (event := await queue.get()) is not None:
                    yield encoder.encode(event)
            finally:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
                active.discard(thread)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return Starlette(
        routes=[
            Route("/", home),
            Route("/cases", list_cases),
            Route("/run", run, methods=["POST"]),
        ]
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(build_app(), host="127.0.0.1", port=8022)
