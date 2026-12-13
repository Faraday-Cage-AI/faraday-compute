"""Print a synthetic, single-tool order lookup fixture for POST /v1/environments/imports."""

import argparse
import hashlib
import json


def orders(tenant, project):
    rows = []
    for i in range(160):
        order = f"ord-{i:04d}"
        status = "hold" if hashlib.sha256(order.encode()).digest()[0] < 128 else "release"
        rows.append(
            {
                "id": order,
                "group": order,
                "input": f"Read the current order ({order}). Return its status.",
                "expected": status,
                "metric": "exact_match",
                "approved": True,
                "review_ref": "synthetic-order-lookup-v1",
                "calls": [
                    {
                        "name": "erp.current_order",
                        "description": "Read the currently selected order. Takes no arguments.",
                        "arguments": {},
                        "result": {"status": status},
                    }
                ],
            }
        )
    return {
        "spec": {
            "name": "order-status",
            "evidence_kind": "synthetic",
            "source_ref": "synthetic://faraday/order-status-v1",
            "policy": {
                "tenant": tenant,
                "project": project,
                "principals": ["fixture-reviewer"],
                "allowed_uses": ["training", "evaluation"],
                "rights_ref": "Synthetic fixtures only",
                "approved_by": "fixture-reviewer",
            },
        },
        "content": "".join(json.dumps(row, separators=(",", ":")) + "\n" for row in rows),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--project", required=True)
    args = parser.parse_args()
    fixture = orders(args.tenant, args.project)
    print(json.dumps({**fixture["spec"], "content": fixture["content"]}))
