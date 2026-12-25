"""Record Python's 422 details for budget request bodies.

Run from the repository root:
    .venv/bin/python backend/cmd/operator/testdata/gen_budget_validation.py
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "src"))
from faraday_compute.inference_budget import BudgetState, InferenceBudget, ReconcileCharge
from faraday_compute.validation import schema_fields, validation_details
from faraday_compute.workspace_budget import Change

root = Path(__file__).resolve().parents[4]
fields = schema_fields(json.loads((root / "docs/operator-inventory/openapi.json").read_text()))
CREATE = '"name":"a","project":"p","max_usd":5,"reserve_per_request_usd":1,"approval_ref":"x"'
CHARGE = '"charge_usd":"1","evidence_ref":"e","expected_revision":0'
POLICY = (
    '"limit_usd":"2","reset_day":1,"storage_reserve_usd":"0","projects":[],"expected_revision":0'
)
bodies = {
    "create": (
        InferenceBudget,
        [
            f"{{{CREATE}}}",
            "{}",
            "[]",
            "null",
            '{"name":"A"}',
            '{"name":5}',
            f'{{{CREATE},"extra":1}}',
            CREATE.replace('"max_usd":5', '"max_usd":"x"').join("{}"),
            CREATE.replace('"max_usd":5', '"max_usd":5.1234567').join("{}"),
            CREATE.replace('"max_usd":5', '"max_usd":-1').join("{}"),
            CREATE.replace('"max_usd":5', '"max_usd":1000000001').join("{}"),
            CREATE.replace('"max_usd":5', '"max_usd":true').join("{}"),
            CREATE.replace('"max_usd":5', '"max_usd":null').join("{}"),
            CREATE.replace('"reserve_per_request_usd":1', '"reserve_per_request_usd":0').join("{}"),
            CREATE.replace('"reserve_per_request_usd":1', '"reserve_per_request_usd":9').join("{}"),
            CREATE.replace('"max_usd":5', '"max_usd":1000001').join("{}"),
            f'{{{CREATE},"max_concurrency":0}}',
            f'{{{CREATE},"max_concurrency":129}}',
            f'{{{CREATE},"max_concurrency":"x"}}',
            f'{{{CREATE},"max_concurrency":2.5}}',
            f'{{{CREATE},"max_concurrency":null}}',
            f'{{{CREATE},"max_concurrency":"8"}}',
            CREATE.replace('"approval_ref":"x"', '"approval_ref":""').join("{}"),
            CREATE.replace('"approval_ref":"x"', '"approval_ref":"   "').join("{}"),
            CREATE.replace('"approval_ref":"x"', '"approval_ref":"%s"' % ("y" * 501)).join("{}"),
            CREATE.replace('"name":"a"', '"name":"%s"' % ("a" * 64)).join("{}"),
        ],
    ),
    "charge": (
        ReconcileCharge,
        [
            f"{{{CHARGE}}}",
            "{}",
            '{"charge_usd":"1"}',
            f'{{{CHARGE},"x":1}}',
            CHARGE.replace('"charge_usd":"1"', '"charge_usd":"abc"').join("{}"),
            CHARGE.replace('"charge_usd":"1"', '"charge_usd":"0.0000001"').join("{}"),
            CHARGE.replace('"charge_usd":"1"', '"charge_usd":-0.5').join("{}"),
            CHARGE.replace('"expected_revision":0', '"expected_revision":-1').join("{}"),
            CHARGE.replace('"expected_revision":0', '"expected_revision":2147483648').join("{}"),
            CHARGE.replace('"expected_revision":0', '"expected_revision":1.5').join("{}"),
            CHARGE.replace('"expected_revision":0', '"expected_revision":"2"').join("{}"),
            CHARGE.replace('"expected_revision":0', '"expected_revision":null').join("{}"),
            CHARGE.replace('"evidence_ref":"e"', '"evidence_ref":""').join("{}"),
        ],
    ),
    "state": (
        BudgetState,
        [
            '{"enabled":true,"reason":"r"}',
            '{"enabled":"yes","reason":"r"}',
            '{"enabled":0,"reason":"r"}',
            '{"enabled":2,"reason":"r"}',
            '{"enabled":"maybe","reason":"r"}',
            '{"enabled":null,"reason":"r"}',
            '{"enabled":true,"reason":""}',
            '{"enabled":true}',
            '{"reason":"r"}',
            "{}",
            '{"enabled":true,"reason":"r","x":1}',
        ],
    ),
    "policy": (
        Change,
        [
            f"{{{POLICY}}}",
            "{}",
            "[]",
            f'{{{POLICY},"archive_usd_per_gib_month":"0.023"}}',
            f'{{{POLICY},"archive_usd_per_gib_month":null}}',
            f'{{{POLICY},"archive_usd_per_gib_month":5}}',
            f'{{{POLICY},"archive_usd_per_gib_month":"abc"}}',
            f'{{{POLICY},"archive_usd_per_gib_month":"0"}}',
            f'{{{POLICY},"archive_usd_per_gib_month":"0.000000001"}}',
            f'{{{POLICY},"expected_profile_sha256":"zz"}}',
            f'{{{POLICY},"expected_profile_sha256":5}}',
            '{{{},"expected_profile_sha256":"{}"}}'.format(POLICY, "a" * 64),
            f'{{{POLICY},"expected_profile_sha256":null}}',
            POLICY.replace('"reset_day":1', '"reset_day":0').join("{}"),
            POLICY.replace('"reset_day":1', '"reset_day":32').join("{}"),
            POLICY.replace('"reset_day":1', '"reset_day":1.0').join("{}"),
            POLICY.replace('"reset_day":1', '"reset_day":"1"').join("{}"),
            POLICY.replace('"reset_day":1', '"reset_day":true').join("{}"),
            POLICY.replace('"expected_revision":0', '"expected_revision":-1').join("{}"),
            POLICY.replace('"expected_revision":0', '"expected_revision":9007199254740992').join(
                "{}"
            ),
            POLICY.replace('"expected_revision":0', '"expected_revision":"0"').join("{}"),
            POLICY.replace('"storage_reserve_usd":"0"', '"storage_reserve_usd":"3"').join("{}"),
            POLICY.replace('"projects":[]', '"projects":{}').join("{}"),
            POLICY.replace('"projects":[]', '"projects":null').join("{}"),
            POLICY.replace('"projects":[]', '"projects":[1]').join("{}"),
            POLICY.replace('"projects":[]', '"projects":[{"project":"a","limit_usd":"1"}]').join(
                "{}"
            ),
            POLICY.replace(
                '"projects":[]', '"projects":[{"project":"A","limit_usd":"x","y":1}]'
            ).join("{}"),
            POLICY.replace('"projects":[]', '"projects":[{"project":"a"}]').join("{}"),
            POLICY.replace('"projects":[]', '"projects":[{"project":"a","limit_usd":"3"}]').join(
                "{}"
            ),
            POLICY.replace(
                '"projects":[]',
                '"projects":[{"project":"a","limit_usd":"1"},{"project":"a","limit_usd":"2"}]',
            ).join("{}"),
            POLICY.replace(
                '"projects":[]',
                '"projects":[{}]'.format(
                    ",".join(f'{{"project":"p{i}","limit_usd":"1"}}' for i in range(33))
                ),
            ).join("{}"),
        ],
    ),
}
out = {}
for key, (model, texts) in bodies.items():
    cases = []
    for text in texts:
        try:
            model.model_validate_json(text)
            cases.append({"body": text})
        except Exception as exc:
            cases.append({"body": text, "detail": validation_details(exc.errors(), fields)})
    out[key] = cases
Path(__file__).with_name("budget_validation.json").write_text(json.dumps(out, indent=1) + "\n")
print({k: len(v) for k, v in out.items()})
