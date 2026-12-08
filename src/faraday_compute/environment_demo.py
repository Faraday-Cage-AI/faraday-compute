"""Synthetic ERP and code fixtures. No model or customer systems involved."""

from .environment_models import EnvironmentSpec
from .source_data import jsonl


def example(tenant):
    tasks = []
    for index in range(60):
        code = index % 2 == 1
        identifier = f"sample-{index:03d}"
        tasks.append(
            {
                "id": identifier,
                "group": f"entity-{index}",
                "input": f"For example {identifier}, find the approved function’s return value."
                if code
                else f"For order {identifier}, report the approved availability status.",
                "expected": str(index * 2)
                if code
                else "available"
                if index % 4 == 0
                else "waiting-for-parts",
                "metric": "exact_match",
                "approved": True,
                "review_ref": "synthetic-example-review",
                "calls": [
                    {
                        "name": "code.read_function" if code else "erp.get_order",
                        "description": "Read the approved function text. Code is not executed."
                        if code
                        else "Read an order from an approved ERP snapshot.",
                        "arguments": {"id": identifier},
                        "result": {"source": f"def example():\n    return {index * 2}"}
                        if code
                        else {"status": "available" if index % 4 == 0 else "waiting-for-parts"},
                    }
                ],
            }
        )
    spec = EnvironmentSpec(
        name="workflow-example",
        evidence_kind="synthetic",
        source_ref="synthetic://faraday/workflow-example-v1",
        policy={
            "tenant": tenant,
            "project": "workflow-example",
            "principals": ["example-reviewer"],
            "allowed_uses": ["training", "evaluation"],
            "rights_ref": "Synthetic fixtures only",
            "approved_by": "example-reviewer",
        },
    )
    return spec, jsonl(tasks).decode()
