"""Record what the Python operator does with budget amounts and configurations.

Run from the repository root: .venv/bin/python backend/internal/budget/testdata/gen_python_cases.py
The Go tests compare ParseUSD and the stored configuration digest with this output.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
from faraday_compute.inference_budget import InferenceBudget, ReconcileCharge
from faraday_compute.portable_runtime import content_digest

amounts = [
    "5",
    "5.00",
    "1.50",
    "1.5000000",
    "05",
    "00.50",
    "5.",
    ".5",
    "+5",
    "-0",
    " 5 ",
    "1e1",
    "1.5e0",
    "0.000001",
    "0.0000010",
    "0.0000001",
    "1000000",
    "1000000000",
    "1000000000.000001",
    "1000000.01",
    "-1",
    "NaN",
    "inf",
    "",
    "  ",
    "1,5",
    "x",
    "0",
    "0.00",
    "123456789.123456",
]
numbers = [
    "5",
    "5.00",
    "1.50",
    "1e1",
    "0.0000010",
    "5e-7",
    "5.1234567",
    "1.0000000",
    "1000000000",
    "1000000000.000001",
    "0",
]


def usd(raw):
    body = f'{{"charge_usd":{raw},"evidence_ref":"e","expected_revision":0}}'
    try:
        value = ReconcileCharge.model_validate_json(body).model_dump(mode="json")["charge_usd"]
        return {"text": value}
    except Exception as exc:
        return {"error": exc.errors()[0]["type"]}


cases = []
for a in amounts:
    cases.append({"json": json.dumps(a), **usd(json.dumps(a))})
for n in numbers:
    cases.append({"json": n, **usd(n)})

configs = []
for name, project, high, per, concurrency, ref in [
    ("alpha", "p", "5", "1", 4, "approval"),
    ("beta-1", "proj-2", "10.50", "0.25", 1, "ticket ü 12"),
    ("gamma", "x", "1000000", "0.000001", 128, "a\u2028b"),
]:
    config = InferenceBudget.model_validate(
        {
            "name": name,
            "project": project,
            "max_usd": high,
            "reserve_per_request_usd": per,
            "max_concurrency": concurrency,
            "approval_ref": ref,
        }
    ).model_dump(mode="json")
    configs.append({"config": config, "digest": content_digest(config)})

out = Path(__file__).with_name("python_budget_cases.json")
out.write_text(json.dumps({"usd": cases, "configs": configs}, indent=1, ensure_ascii=False) + "\n")
print(len(cases), "amounts,", len(configs), "configs")
