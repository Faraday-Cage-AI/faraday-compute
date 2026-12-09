"""Public synthetic examples. Never read tenant configuration, stored data or credentials."""

import json

CONTENT_TRACE_ID = "11111111-1111-4111-8111-111111111111"
METADATA_TRACE_ID = "22222222-2222-4222-8222-222222222222"
OUTCOME_ID = "33333333-3333-4333-8333-333333333333"

POLICY = {
    "tenant": "demo",
    "project": "synthetic",
    "principals": ["example-reviewer"],
    "allowed_uses": ["training", "evaluation"],
    "rights_ref": "Synthetic API example; no customer data",
    "approved_by": "example-reviewer",
}
TRACE = {
    "project": "synthetic",
    "workflow": "shipment-review",
    "evidence_kind": "synthetic",
    "source_kind": "code",
    "source_ref": "synthetic:order-service",
    "code_revision": "example-revision",
    "outcome": "completed",
    "duration_ms": 12,
}

TRACE_EXAMPLES = {
    "timing": {
        "summary": "Timing only",
        "description": "No request, answer, tool result or later-outcome permission is recorded.",
        "value": {**TRACE, "trace_id": METADATA_TRACE_ID},
    },
    "workflow": {
        "summary": "Request, tool step and outcome permission",
        "description": (
            "Synthetic fixture. Set the tenant and approved workload policy. Send "
            "this before the later-outcome example."
        ),
        "value": {
            **TRACE,
            "trace_id": CONTENT_TRACE_ID,
            "consent": {
                "policy": POLICY,
                "fields": ["input", "output", "calls", "outcomes"],
                "retention_days": 1,
                "redaction_ref": "Synthetic fixture; no personal data",
            },
            "content": {
                "input": "Can synthetic order SO-1042 ship?",
                "output": "No, it has a credit hold.",
                "calls": [
                    {
                        "name": "erp.get_order",
                        "description": "Recorded synthetic order status",
                        "arguments": {"order_id": "SO-1042"},
                        "result": {"credit_hold": True},
                    }
                ],
            },
        },
    },
}

OUTCOME_EXAMPLES = {
    "shipment": {
        "summary": "Later shipment result",
        "description": (
            "Send the permitted workflow trace first. Keep the same outcome ID, "
            "observation time and payload for retries; use a new ID for new evidence."
        ),
        "value": {
            "outcome_id": OUTCOME_ID,
            "project": "synthetic",
            "trace_id": CONTENT_TRACE_ID,
            "signal": "shipment-approved",
            "value": "failure",
            "basis": "system_record",
            "observed_at": "2026-01-01T12:00:00Z",
            "evidence_ref": "synthetic:shipment-event-1042",
            "note": "Synthetic shipment approval was denied because the credit hold remains.",
        },
    },
}

SOURCE_BASE = {
    "name": "synthetic-orders",
    "project": "synthetic",
    "evidence_kind": "synthetic",
    "principals": POLICY["principals"],
    "rights_ref": POLICY["rights_ref"],
    "approved_by": POLICY["approved_by"],
    "approved_for_training_and_evaluation": True,
}
SOURCE_EXAMPLES = {
    "jsonl": {
        "summary": "JSONL export",
        "description": (
            "An approved export, not a live ERP connection. Content is text inside a JSON request."
        ),
        "value": {
            **SOURCE_BASE,
            "kind": "erp_jsonl",
            "content": json.dumps(
                {
                    "id": "SO-1042",
                    "entity": "order-1042",
                    "input": "Can SO-1042 ship?",
                    "expected": "hold",
                }
            )
            + "\n",
        },
    },
    "csv": {
        "summary": "CSV export",
        "description": (
            "The first row names the fields. Importing does not train a model or "
            "grant source-system access."
        ),
        "value": {
            **SOURCE_BASE,
            "kind": "erp_csv",
            "content": "id,entity,input,expected\nSO-1042,order-1042,Can SO-1042 ship?,hold\n",
        },
    },
}


def _tasks():
    # One synthetic group in each deterministic partition for this seed. Three
    # examples demonstrate import/replay only, not model quality or generalization.
    for number in (0, 3, 34):
        yield {
            "id": f"example-{number}",
            "group": f"example-order-{number}",
            "input": f"Can synthetic order {number} ship?",
            "expected": "hold",
            "metric": "exact_match",
            "approved": True,
            "review_ref": "synthetic:reviewed-api-example",
            "calls": [
                {
                    "name": "erp.get_order",
                    "description": "Read the recorded fixture; no live ERP request",
                    "arguments": {"order_id": str(number)},
                    "result": {"credit_hold": True},
                }
            ],
        }


ENVIRONMENT_EXAMPLES = {
    "tasks": {
        "summary": "Reviewed workflow tasks",
        "description": (
            "Three synthetic groups, one per partition. For a trace export, include "
            "its real trace_export_id and exact exported tasks so source permission "
            "remains linked."
        ),
        "value": {
            "name": "synthetic-shipment-check",
            "evidence_kind": "synthetic",
            "policy": POLICY,
            "source_ref": "synthetic:reviewed-api-example",
            "format": "tasks",
            "content": "".join(json.dumps(task) + "\n" for task in _tasks()),
        },
    },
}
