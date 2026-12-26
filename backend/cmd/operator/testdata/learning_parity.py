"""Let the Python operator read, write and judge what a Go test prepared (FAR-91).

    learning_parity.py URL SCHEMA corrections JSON   record and approve corrections
    learning_parity.py URL SCHEMA capability ID      Python's verified capability record
    learning_parity.py URL SCHEMA context NAME WORKFLOW SCOPE  LearningService.context
    learning_parity.py URL SCHEMA export ID          the files Python exports for a capability
    learning_parity.py URL SCHEMA load-seed ID       journal several load runs through the recorder
    learning_parity.py URL SCHEMA load-list          BenchmarkService.list()
    learning_parity.py URL SCHEMA load-get RUN       BenchmarkService.get(run)
    learning_parity.py URL SCHEMA validate MODEL JSON  Pydantic's verdict on each body
    learning_parity.py URL SCHEMA score JSON         score_report for each {"report", "policy"}
    learning_parity.py URL SCHEMA reports JSON       save each {"capability_id", "report"}

The Go tests compare the output with their own. The URL and schema select the
workspace; nothing here touches the Go process.
"""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from faraday_compute.benchmark_store import BenchmarkService
from faraday_compute.config import Settings
from faraday_compute.decision_models import DecisionPolicy, ScorecardRequest
from faraday_compute.decisions import score_report
from faraday_compute.learning import LearningService
from faraday_compute.learning_models import (
    Activation,
    CapabilitySpec,
    ContextRequest,
    Correction,
    Deactivation,
    Review,
)
from faraday_compute.portable_runtime import content_digest
from faraday_compute.validation import schema_fields, validation_details

ROOT = Path(__file__).resolve().parents[4]
FIELDS = schema_fields(json.loads((ROOT / "docs/operator-inventory/openapi.json").read_text()))
MODELS = {
    "policy": DecisionPolicy,
    "capability": CapabilitySpec,
    "scorecard": ScorecardRequest,
    "correction": Correction,
    "review": Review,
    "activation": Activation,
    "deactivation": Deactivation,
    "context": ContextRequest,
}


def say(value):
    # Serialize as the API does, so Decimal and datetime values read the same.
    print(json.dumps(jsonable_encoder(value), sort_keys=True))


def validate(model, bodies):
    out = []
    for body in bodies:
        try:
            value = MODELS[model].model_validate_json(body)
        except ValidationError as exc:
            out.append({"detail": validation_details(exc.errors(), FIELDS)})
            continue
        item = {"ok": True}
        if model == "policy":
            content = value.model_dump(mode="json")
            digest = content_digest(content)
            item["content"] = content
            item["id"] = content_digest(
                {"kind": "policies", "tenant": "demo", "content_digest": digest}
            )
        out.append(item)
    return out


def score(case):
    policy = DecisionPolicy.model_validate(case["policy"])
    content = policy.model_dump(mode="json")
    digest = content_digest(content)
    record = {
        "id": content_digest({"kind": "policies", "tenant": "demo", "content_digest": digest}),
        "digest": digest,
        "content": content,
    }
    try:
        card = score_report(case["report"], record)
    except KeyError:
        return {"status": 404}
    except ValueError as exc:
        return {"status": 422, "detail": str(exc)}
    return {
        "status": 201,
        "content": card,
        "id": content_digest(
            {"kind": "scorecards", "tenant": "demo", "content_digest": content_digest(card)}
        ),
    }


def load_events(record, capability):
    """Journal runs shaped like run_load's: finished, interrupted, stopped and empty."""

    def plan(batches, **extra):
        return {
            "capability_digest": capability["digest"],
            "plan_digest": "p" * 64,
            "evidence_kind": "customer",
            "targets": [{"name": "a"}, {"name": "b"}],
            "load": {"concurrency": 2},
            "requests_planned": sum(len(b["case_ids"]) for b in batches),
            "batches": batches,
            **extra,
        }

    def batch(name, phase, cases, arm="baseline"):
        return {
            "id": name,
            "target": "a",
            "arm": arm,
            "phase": phase,
            "repetition": 1,
            "case_ids": cases,
        }

    def row(sequence, b, case, result=None):
        return {
            "sequence": sequence,
            "batch_id": b["id"],
            "target": b["target"],
            "arm": b["arm"],
            "phase": b["phase"],
            "repetition": b["repetition"],
            "case_id": case,
            "result": result,
        }

    def ok(case, latency, **extra):
        return {
            "case_id": case,
            "passed": True,
            "error": None,
            "latency_ms": latency,
            "prompt_tokens": 40,
            "completion_tokens": 9,
            "usage_reported": True,
            **extra,
        }

    ids = []
    # A finished run with a failed request, a float latency and unicode case names.
    warm, measured = (
        batch("w1", "warmup", ["c1"]),
        batch("m1", "measured", ["c1", "c2", "ç3"], "with_lessons"),
    )
    started = {
        "kind": "endpoint_load",
        "schema_version": 1,
        "plan": plan([warm, measured]),
        "transport": "http",
        "status": "incomplete",
        "activation_eligible": False,
        "batches": [],
        "requests": [],
        "elapsed_seconds": 0,
    }
    run, rec = record(capability["id"])
    ids.append(run)
    rec("started", started)
    sequence = 0
    for b in (warm, measured):
        rows = []
        for case in b["case_ids"]:
            r = row(sequence, b, case)
            rec("scheduled", r)
            result = (
                ok(case, 12.5 + sequence)
                if case != "c2"
                else {
                    "case_id": case,
                    "passed": False,
                    "error": "TimeoutError",
                    "latency_ms": None,
                    "usage_reported": False,
                }
            )
            r["result"] = result
            rec("result", r)
            rows.append(r)
            sequence += 1
        done = sum(1 for r in rows)
        rec(
            "batch",
            {
                **b,
                "summary": {"completed": done},
                "elapsed_seconds": 0.25,
                "completed_per_second": done / 0.25,
                "accepted_per_second": 4.0,
                "complete": True,
            },
        )
    rec(
        "finished",
        {
            "status": "completed",
            "elapsed_seconds": 1.5,
            "summary": {},
            "measured": {},
            "warmup": {},
            "requests": [],
        },
    )
    # A hard stop: requests settled in a batch that never recorded its completion,
    # one request still pending and one batch never started.
    b1, b2 = (
        batch("a1", "measured", ["c1", "c2", "c3"]),
        batch("a2", "measured", ["c1"], "with_lessons"),
    )
    run, rec = record(capability["id"])
    ids.append(run)
    rec("started", {**started, "plan": plan([b1, b2])})
    for i, case in enumerate(b1["case_ids"]):
        r = row(i, b1, case)
        rec("scheduled", r)
        if i < 2:
            r["result"] = ok(case, 30 + i, prompt_tokens=10, completion_tokens=3)
            rec("result", r)
    # Stopped by deadline: not-sent requests and unreported usage.
    b3 = batch("s1", "measured", ["c1", "c2"])
    run, rec = record(capability["id"])
    ids.append(run)
    rec(
        "started",
        {**started, "transport": "fixture", "plan": plan([b3], evidence_kind="synthetic")},
    )
    for i, case in enumerate(b3["case_ids"]):
        r = row(i, b3, case)
        rec("scheduled", r)
        r["result"] = {"not_sent": True} if i else ok(case, 7, usage_reported=False)
        rec("result", r)
    rec(
        "batch",
        {
            **b3,
            "summary": {},
            "elapsed_seconds": 1e-09,
            "completed_per_second": 1e9,
            "accepted_per_second": 1e9,
            "complete": False,
        },
    )
    rec("finished", {"status": "deadline_reached", "elapsed_seconds": 2, "requests": []})
    # Planned and never dispatched.
    run, rec = record(capability["id"])
    ids.append(run)
    rec("started", {**started, "plan": plan([batch("n1", "measured", ["c1"])])})
    return ids


def main():
    url, schema, command, *args = sys.argv[1:]
    with tempfile.TemporaryDirectory() as data:
        settings = Settings(
            data_dir=Path(data), token="x" * 40, database_url=url, database_schema=schema
        )
        learning = LearningService(settings)
        benchmark = BenchmarkService(learning)
        if command == "corrections":
            out = []
            for spec in json.loads(args[0]):
                made = learning.record(Correction.model_validate(spec))
                reviewed = learning.review(
                    made["id"], Review(digest=made["digest"], reviewer="python-reviewer")
                )
                out.append({"id": reviewed["id"], "digest": reviewed["digest"]})
            say(out)
        elif command == "capability":
            say(learning.capability(args[0]))
        elif command == "context":
            say(learning.context(args[0], args[1], json.loads(args[2])))
        elif command == "export":
            with tempfile.TemporaryDirectory() as target:
                dest = Path(target) / "bundle"
                learning.export(args[0], dest)
                say({p.name: p.read_text() for p in sorted(dest.iterdir())})
        elif command == "load-seed":
            say(load_events(benchmark.recorder, learning.capability(args[0])))
        elif command == "load-list":
            say(benchmark.list())
        elif command == "load-get":
            say(benchmark.get(args[0]))
        elif command == "validate":
            say(validate(args[0], json.loads(args[1])))
        elif command == "score":
            say([score(case) for case in json.loads(args[0])])
        elif command == "reports":
            say(
                [learning.save_report(c["capability_id"], c["report"]) for c in json.loads(args[0])]
            )
        else:
            raise SystemExit("unknown command")


main()
