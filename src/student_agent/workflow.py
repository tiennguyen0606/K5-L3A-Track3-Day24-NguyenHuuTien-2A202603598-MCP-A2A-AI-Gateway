from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from . import OUTPUT_SCHEMA_VERSION
from .fallback import insufficient_evidence_output
from .resilience import GatewayError, ResilientGateway
from .trace import TraceWriter

Record = dict[str, Any]


def cents(value: Any) -> int:
    return int((Decimal(str(value)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ids(rows: list[Record], key: str) -> list[str]:
    return list(dict.fromkeys(row[key] for row in rows if row.get(key)))[:20]


@dataclass
class Decision:
    issue: str
    cause: str
    party: str = "unknown"
    party_id: str | None = None
    action: str | None = None
    lines: list[Record] = field(default_factory=list)
    conflicts: list[Record] = field(default_factory=list)

    def refund(self, code: str, amount: int, entity: str) -> None:
        if amount > 0:
            self.lines.append(
                {"reason_code": code, "amount_brl": amount / 100, "entity_id": entity}
            )


class Investigation:
    def __init__(self, case: Record, gateway: ResilientGateway, trace: TraceWriter) -> None:
        self.case_id = case["case_id"]
        self.gateway = gateway
        self.trace = trace
        self.evidence: list[Record] = []

    def emit(self, event_type: str, actor: str, **fields: Any) -> None:
        self.trace.emit(case_id=self.case_id, event_type=event_type, actor=actor, **fields)

    async def ask(self, agent: str, tool: str, **args: str) -> Record:
        self.emit("task_assigned", "coordinator", target=agent, decision_code=tool.upper())
        try:
            envelope = await self.gateway.call(tool, case_id=self.case_id, **args)
        except GatewayError as exc:
            self.emit(
                "handoff", agent, target="coordinator", decision_code=f"TOOL_{exc.kind.upper()}"
            )
            raise
        data = envelope["data"]
        refs = [envelope["evidence_ref"]]
        self.evidence.append(envelope)
        self.emit("tool_result_consumed", agent, tool_name=tool, evidence_refs=refs)
        code = "EVIDENCE_NOT_FOUND" if data.get("found") is False else "EVIDENCE_RECEIVED"
        self.emit("handoff", agent, target="coordinator", decision_code=code, evidence_refs=refs)
        return data

    async def policy(self, topic: str) -> Record:
        return await self.ask("policy-agent", "get_policy", topic=topic)

    def finalize(self, output: Record) -> Record:
        sources = {}
        for envelope in self.evidence:
            data = envelope["data"]
            if data.get("found") is not False:
                sources.setdefault(envelope["domain"], []).append(data)
        items = [item for data in sources.get("item", []) for item in data["items"]]
        payments = [row for data in sources.get("payment", []) for row in data["payments"]]
        refunds = [row for data in sources.get("refund", []) for row in data["refunds"]]
        entities = {
            "order_ids": ids(sources.get("order", []), "order_id"),
            "item_ids": ids(items, "item_id"),
            "seller_ids": ids(items, "seller_id"),
            "payment_references": ids(payments + refunds, "payment_reference"),
            "shipment_ids": ids(sources.get("shipment", []), "shipment_id"),
        }
        refund_entities = set(
            entities["order_ids"] + entities["payment_references"] + ids(refunds, "refund_id")
        )
        refs = list(dict.fromkeys(row["evidence_ref"] for row in self.evidence))
        assessment = output["assessment"]
        finance = output["financial_resolution"]
        amount = cents(finance["recommended_refund_brl"])
        valid = (
            len(refs) <= 30
            and set(output["evidence_refs"]) == set(refs)
            and all(
                set(values) <= set(entities[key])
                for key, values in output["affected_entities"].items()
            )
            and len(finance["refund_lines"]) <= 10
            and all(line["entity_id"] in refund_entities for line in finance["refund_lines"])
            and amount == sum(cents(line["amount_brl"]) for line in finance["refund_lines"])
            and (assessment["case_status"] == "action_required" or amount == 0)
            and (assessment["case_status"] != "action_required" or output["resolution_actions"])
            and 0 <= assessment["confidence"] <= 1
            and (
                assessment["primary_issue"] != "insufficient_evidence"
                or assessment["confidence"] <= 0.3
            )
        )
        if not valid:
            output = insufficient_evidence_output(
                self.case_id,
                reason="VERIFICATION_FAILED",
                evidence_refs=refs,
            )
        self.emit(
            "verification_completed",
            "verifier",
            decision_code="PASS" if valid else "VERIFICATION_FAILED",
            evidence_refs=output["evidence_refs"],
        )
        return output

    @property
    def refs(self) -> list[str]:
        return list(dict.fromkeys(row["evidence_ref"] for row in self.evidence))


async def solve_case(
    case: Record,
    gateway: ResilientGateway,
    trace: TraceWriter,
) -> Record:
    """Route a complaint to specialists and verify the resulting evidence-backed decision."""
    work = Investigation(case, gateway, trace)
    entities: Record = {
        "order_ids": [],
        "item_ids": [],
        "seller_ids": [],
        "payment_references": [],
        "shipment_ids": [],
    }

    async def investigate(order_id: str) -> Decision:
        order = await work.ask("order-agent", "get_order", order_id=order_id)
        if order.get("found") is False:
            return Decision("insufficient_evidence", "ORDER_NOT_FOUND")
        entities["order_ids"] = ids([order], "order_id")
        message = case["customer_message"].casefold()
        status = order.get("order_status")
        if "cancel" in message and "refund" in message and "still charged" not in message:
            refund_data = await work.ask("refund-agent", "get_refunds", order_id=order_id)
            if refunds := refund_data["refunds"]:
                entities["payment_references"] = ids(refunds, "payment_reference")
                return await assess_refunds(work, case, refunds)

        item_data = await work.ask("order-agent", "get_order_items", order_id=order_id)
        items = item_data["items"]
        entities["item_ids"] = ids(items, "item_id")
        entities["seller_ids"] = ids(items, "seller_id")
        if any(term in message for term in ("late", "promised date", "never received")):
            shipment = await work.ask("shipment-agent", "get_shipment", order_id=order_id)
            entities["shipment_ids"] = ids([shipment], "shipment_id")
            return await assess_shipment(work, order, items, shipment, "never received" in message)

        payment_data = await work.ask("payment-agent", "get_payments", order_id=order_id)
        payments = [row for row in payment_data["payments"] if row.get("status") == "captured"]
        entities["payment_references"] = ids(payments, "payment_reference")
        if status in {"canceled", "unavailable"} and payments:
            if status == "unavailable":
                for seller_id in entities["seller_ids"]:
                    await work.ask("order-agent", "get_seller", seller_id=seller_id)
            return await assess_closed_order(work, order, items, payments)
        return await assess_payments(work, order_id, items, payments)

    order_ids = list(dict.fromkeys(case["referenced_order_ids"]))
    if len(order_ids) == 1:
        decision = await investigate(order_ids[0])
    else:
        decision = Decision("insufficient_evidence", "AMBIGUOUS_ORDER_SCOPE")

    if decision.issue == "insufficient_evidence":
        output = insufficient_evidence_output(
            work.case_id,
            reason=decision.cause,
            evidence_refs=work.refs,
        )
        output["affected_entities"] = entities
        output["data_conflicts"] = decision.conflicts
    else:
        no_action = decision.issue in {"valid_split_payment", "unsupported_claim"}
        output = {
            "schema_version": OUTPUT_SCHEMA_VERSION,
            "case_id": work.case_id,
            "assessment": {
                "primary_issue": decision.issue,
                "case_status": "no_action" if no_action else "action_required",
                "confidence": 0.90 if decision.conflicts else 0.96,
            },
            "affected_entities": entities,
            "root_cause_analysis": {
                "ranked_causes": [{"cause_code": decision.cause, "rank": 1}],
                "responsible_parties": [
                    {"party_type": decision.party, "party_id": decision.party_id}
                ],
            },
            "evidence_refs": work.refs,
            "data_conflicts": decision.conflicts,
            "financial_resolution": {
                "currency": "BRL",
                "recommended_refund_brl": sum(cents(line["amount_brl"]) for line in decision.lines)
                / 100,
                "refund_lines": decision.lines,
            },
            "resolution_actions": [decision.action] if decision.action else [],
        }
    return work.finalize(output)


def paid_total(payments: list[Record]) -> int:
    return sum(cents(row["payment_value"]) for row in payments)


def freight_total(items: list[Record]) -> int:
    return sum(cents(row["freight_value"]) for row in items)


async def assess_payments(
    work: Investigation,
    order_id: str,
    items: list[Record],
    payments: list[Record],
) -> Decision:
    policy = await work.policy("payments")
    seen = set()
    duplicates = []
    for payment in sorted(payments, key=lambda row: row.get("payment_sequential", 0)):
        key = payment.get("authorization_id"), cents(payment["payment_value"])
        if key[0] and key in seen:
            duplicates.append(payment)
        seen.add(key)

    if duplicates:
        if "refund the duplicate capture" not in policy.get("duplicate_capture", "").lower():
            return Decision("insufficient_evidence", "DUPLICATE_POLICY_UNCLEAR")
        decision = Decision(
            "duplicate_charge",
            "DUPLICATE_CAPTURE",
            "payment_provider",
            action="REFUND_DUPLICATE_CAPTURE",
        )
        for row in duplicates:
            decision.refund(
                "DUPLICATE_CAPTURE", cents(row["payment_value"]), row["payment_reference"]
            )
        return decision
    if not items or not payments:
        return Decision("insufficient_evidence", "PAYMENT_OR_ITEM_MISSING")
    expected = sum(cents(row["price"]) for row in items) + freight_total(items)
    excess = paid_total(payments) - expected
    if excess > 0:
        if "refund the difference" not in policy.get("overcharge", "").lower():
            return Decision("insufficient_evidence", "OVERCHARGE_POLICY_UNCLEAR")
        decision = Decision(
            "payment_mismatch", "PAYMENT_OVERCHARGE", "platform", action="REFUND_OVERCHARGE"
        )
        decision.refund("PAYMENT_OVERCHARGE", excess, order_id)
        return decision
    if excess == 0 and len(payments) > 1:
        if "valid" not in policy.get("split_payment", "").lower():
            return Decision("insufficient_evidence", "SPLIT_PAYMENT_POLICY_UNCLEAR")
        return Decision("valid_split_payment", "VALID_SPLIT_PAYMENT")
    if excess == 0:
        return Decision("unsupported_claim", "PAYMENT_MATCHES_ORDER")
    return Decision("insufficient_evidence", "PAYMENT_BELOW_ORDER_TOTAL")


async def assess_closed_order(
    work: Investigation,
    order: Record,
    items: list[Record],
    payments: list[Record],
) -> Decision:
    policy = await work.policy("refund")
    rule = policy.get("canceled_or_unavailable_after_payment", "").lower()
    if rule != "refund_full" and "refund the full amount captured" not in rule:
        return Decision("insufficient_evidence", "REFUND_POLICY_UNCLEAR")
    if order["order_status"] == "unavailable":
        sellers = ids(items, "seller_id")
        decision = Decision(
            "unavailable_order_paid",
            "ORDER_UNAVAILABLE",
            "seller",
            sellers[0] if len(sellers) == 1 else None,
            "ISSUE_FULL_REFUND",
        )
    else:
        decision = Decision(
            "canceled_order_paid", "ORDER_CANCELED", "platform", action="ISSUE_FULL_REFUND"
        )
    if decision.party == "seller" and not decision.party_id:
        decision.party = "unknown"
    decision.refund(decision.cause, paid_total(payments), order["order_id"])
    return decision


def timestamp(value: str) -> datetime:
    # Olist and the simulated records use the same clock for their stored timestamps.
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


async def assess_refunds(work: Investigation, case: Record, refunds: list[Record]) -> Decision:
    policy = await work.policy("refund_sla")
    if len(refunds) != 1:
        return Decision("insufficient_evidence", "AMBIGUOUS_REFUND_RECORDS")
    refund = refunds[0]
    if refund["status"] == "failed":
        if "re-issue the full refund amount" not in policy.get("failed_refund", "").lower():
            return Decision("insufficient_evidence", "FAILED_REFUND_POLICY_UNCLEAR")
        decision = Decision(
            "refund_failed", "REFUND_PROCESSING_FAILED", "payment_provider", action="REISSUE_REFUND"
        )
        decision.refund("FAILED_REFUND", cents(refund["amount"]), refund["refund_id"])
        return decision
    if refund["status"] == "pending" and refund.get("requested_at"):
        days = policy.get("processing_days")
        if (
            not isinstance(days, int)
            or "no new refund" not in policy.get("pending_within_sla", "").lower()
        ):
            return Decision("insufficient_evidence", "PENDING_REFUND_POLICY_UNCLEAR")
        requested = timestamp(refund["requested_at"])
        deadline = requested + timedelta(days=days)
        if refund.get("expected_by"):
            deadline = min(deadline, timestamp(refund["expected_by"]))
        if requested <= timestamp(case["received_at"]) <= deadline:
            return Decision(
                "refund_pending",
                "REFUND_WITHIN_SLA",
                "platform",
                action="INFORM_CUSTOMER_OF_EXPECTED_REFUND_DATE",
            )
    return Decision("insufficient_evidence", "REFUND_STATUS_REQUIRES_REVIEW")


async def assess_shipment(
    work: Investigation,
    order: Record,
    items: list[Record],
    shipment: Record,
    claims_non_delivery: bool,
) -> Decision:
    if shipment.get("found") is False:
        return Decision("insufficient_evidence", "SHIPMENT_NOT_FOUND")
    policy = await work.policy("late_delivery")
    delivered = shipment.get("delivered_at")
    recorded = order.get("order_delivered_customer_date")
    estimated = order.get("order_estimated_delivery_date")
    conflicts = []
    if delivered and recorded and timestamp(delivered) != timestamp(recorded):
        sources = await work.policy("data_sources")
        preferred = (
            "carrier tracking (shipment) is authoritative"
            in sources.get("delivery_date", "").lower()
        )
        conflicts.append(
            {
                "field": "delivered_at",
                "sources": ["order", "shipment"],
                "selected_source": "shipment" if preferred else None,
                "resolution_code": "PREFER_CARRIER_TRACKING"
                if preferred
                else "MANUAL_SOURCE_REVIEW",
            }
        )
        if not preferred:
            return Decision("insufficient_evidence", "DELIVERY_SOURCE_UNCLEAR", conflicts=conflicts)

    if not delivered or not estimated:
        return Decision("insufficient_evidence", "DELIVERY_DATE_MISSING", conflicts=conflicts)
    if claims_non_delivery or timestamp(delivered).date() <= timestamp(estimated).date():
        cause = "CARRIER_CONFIRMS_DELIVERY" if claims_non_delivery else "DELIVERED_ON_TIME"
        return Decision("unsupported_claim", cause, conflicts=conflicts)

    handover = shipment.get("handed_to_carrier_at")
    if not handover or not items or any(not row.get("shipping_limit_date") for row in items):
        return Decision("insufficient_evidence", "HANDOVER_DATE_MISSING", conflicts=conflicts)
    if "refund the total freight_value" not in policy.get("compensation", "").lower():
        return Decision("insufficient_evidence", "DELIVERY_POLICY_UNCLEAR", conflicts=conflicts)
    limits = [timestamp(row["shipping_limit_date"]) for row in items]
    latest = max(limits)
    if timestamp(handover) > latest:
        sellers = ids(
            [row for row, limit in zip(items, limits, strict=True) if limit == latest], "seller_id"
        )
        decision = Decision(
            "late_delivery_seller",
            "SELLER_HANDOVER_LATE",
            "seller",
            sellers[0] if len(sellers) == 1 else None,
            "REFUND_FREIGHT",
            conflicts=conflicts,
        )
    else:
        decision = Decision(
            "late_delivery_logistics",
            "CARRIER_DELIVERY_LATE",
            "logistics_provider",
            shipment.get("carrier_id"),
            "REFUND_FREIGHT",
            conflicts=conflicts,
        )
    decision.refund("LATE_DELIVERY_FREIGHT", freight_total(items), order["order_id"])
    return decision
