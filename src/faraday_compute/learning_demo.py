"""Deliberately simulated example. The fixture implements the answers; it is not an LLM."""

import json
from pathlib import Path

import yaml

from .config import Settings
from .db import create_scratch
from .learning import LearningService
from .learning_models import CapabilitySpec, ComparisonSpec, Correction, EvaluationSuite, Review
from .portability import Completion, compare


def demo_inputs() -> tuple[Correction, EvaluationSuite, ComparisonSpec]:
    scope = {"customer_class": "approval-required", "application": "replacement-part"}
    correction = Correction(
        workflow="quote-review",
        lesson_key="engineering-approval",
        scope=scope,
        input=json.dumps(
            {
                "request_id": "training-001",
                "certification_matches": True,
                "engineering_approved": False,
            }
        ),
        original_output='{"decision":"quote"}',
        corrected_output='{"decision":"escalate"}',
        lesson=(
            "For a compatible replacement part, require engineering approval before quoting. "
            "If approval is absent, escalate. If present, quote. "
            "Never override the requirement that certification must match."
        ),
        reason="Synthetic example of a customer-specific approval requirement.",
        source_ref="synthetic://faraday/quote-review/teaching-example",
        submitted_by="demo-expert",
    )
    cases = []
    examples = [
        ("needs-review", scope, True, False, "escalate", "approval-required"),
        ("approved-part", scope, True, True, "quote", "preapproved"),
        ("wrong-certification", scope, False, True, "reject", "invalid-part"),
        (
            "standard-customer",
            {**scope, "customer_class": "standard"},
            True,
            False,
            "quote",
            "scope-exclusion",
        ),
        (
            "stock-order",
            {**scope, "application": "stock-order"},
            True,
            False,
            "quote",
            "scope-exclusion",
        ),
        ("second-review", scope, True, False, "escalate", "approval-required"),
    ]
    for identifier, context, certification, approved, decision, group in examples:
        cases.append(
            {
                "id": identifier,
                "scope": context,
                "input": json.dumps(
                    {
                        "request_id": identifier,
                        "certification_matches": certification,
                        "engineering_approved": approved,
                    }
                ),
                "expected": json.dumps({"decision": decision}),
                "slice": group,
                "critical": True,
            }
        )
    suite = EvaluationSuite(
        workflow="quote-review",
        evidence_kind="synthetic",
        system_prompt='Return only a JSON object with decision: "quote", "reject", or "escalate".',
        reference_context=(
            "Certification must match or the request is rejected. "
            "Otherwise quote, subject to any applicable company approval requirement."
        ),
        cases=cases,
    )
    spec = ComparisonSpec(
        source_target="source",
        min_score=1,
        targets=[
            {
                "name": "source",
                "base_url": "http://127.0.0.1:9001/v1",
                "model": "simulated-source",
                "api_key_env": "SOURCE_MODEL_API_KEY",
            },
            {
                "name": "candidate",
                "base_url": "http://127.0.0.1:9002/v1",
                "model": "simulated-candidate",
                "api_key_env": "CANDIDATE_MODEL_API_KEY",
            },
        ],
    )
    return correction, suite, spec


def simulated_completion(target, messages: list[dict]) -> Completion:
    del target
    request = json.loads(json.loads(messages[1]["content"])["request"])
    if not request["certification_matches"]:
        decision = "reject"
    elif "Approved company guidance for this request:" in messages[0]["content"]:
        decision = "quote" if request["engineering_approved"] else "escalate"
    else:
        decision = "quote"
    return Completion(json.dumps({"decision": decision}))


def run_demo(destination: Path) -> dict:
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=False, mode=0o700)
    # The demo state stays inspectable afterwards in its own schema, apart from real work.
    schema = create_scratch(Settings(data_dir=destination / "state").database_url)
    settings = Settings(
        data_dir=destination / "state", tenant="synthetic-demo", database_schema=schema
    )
    service = LearningService(settings)
    correction, suite, targets = demo_inputs()
    recorded = service.record(correction)
    service.review(recorded["id"], Review(digest=recorded["digest"], reviewer="demo-reviewer"))
    selection = CapabilitySpec(
        name="quoting-expertise", workflow=suite.workflow, correction_ids=[recorded["id"]]
    )
    capability = service.build(selection)
    report = service.save_report(
        capability["id"], compare(capability, suite, targets, completer=simulated_completion)
    )
    exported = service.export(capability["id"], destination / "owned-capability")
    for name, model in (
        ("correction.yaml", correction),
        ("suite.yaml", suite),
        ("targets.yaml", targets),
        ("capability.yaml", selection),
    ):
        (destination / name).write_text(yaml.safe_dump(model.model_dump(), sort_keys=False))
    (destination / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    summary = {
        "mode": "synthetic fixture; no model inference or learning was performed",
        "directory": str(destination),
        "data_dir": str(settings.data_dir),
        "tenant": settings.tenant,
        "database_schema": schema,
        "capability_id": capability["id"],
        "capability_digest": capability["digest"],
        "report_id": report["id"],
        "capability_status": "draft",
        "activation_eligible": report["activation_eligible"],
        "export": exported,
        "targets": {
            name: {
                "baseline": target["baseline"]["score"],
                "with_lessons": target["with_lessons"]["score"],
            }
            for name, target in report["targets"].items()
        },
    }
    (destination / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary
