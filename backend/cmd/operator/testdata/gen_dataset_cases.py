"""Regenerate testdata/dataset_cases.json from the Python operator's own dataset builder.

    uv run python backend/cmd/operator/testdata/gen_dataset_cases.py \
        backend/cmd/operator/testdata/dataset_cases.json

Each fixture imports fixed JSONL text as a snapshot and builds datasets from it with
SourceStore.build, recording the snapshot and dataset identifiers, counts, file digests
(the identifier commits to the lineage file, so equal identifiers mean equal splits), or the
error text. dataset_build_test.go replays them in Go.
Everything is synthetic and derived from fixed seeds.
"""

import json
import random
import sys
import tempfile
from pathlib import Path

from faraday_compute.source_data import SourceStore
from faraday_compute.source_models import DatasetSpec, SourceSpec

rng = random.Random(11)


def rows(count, *, groups, prefix="Order", extra=None):
    out = []
    for n in range(count):
        row = {
            "id": f"r{n:04d}",
            "question": f"{prefix} {n}: can it ship?",
            "answer": ["yes", "no", "hold"][n % 3],
            "worse": ["maybe", "yes", "no"][n % 3],
            "entity": groups(n),
            "payload": {"ship": n % 3 != 0, "n": n, "ratio": n / 7},
            "payload_text": json.dumps({"n": n, "ship": n % 3 != 0}),
        }
        row.update(extra(n) if extra else {})
        out.append(row)
    return out


def jsonl(items):
    return "\n".join(json.dumps(item, ensure_ascii=False) for item in items) + "\n"


fixtures = {
    "wide": jsonl(rows(240, groups=lambda n: f"company-{n % 60:03d}")),
    "unicode": jsonl(
        rows(
            90,
            groups=lambda n: (
                ["Ünïcode ☃", "日本語", "ﬁne", "İstanbul", "Straße", " pad "][n % 6] + str(n % 15)
            ),
            prefix="Zażółć gęślą jaźń",
        )
    ),
    "integers": jsonl(rows(60, groups=lambda n: n % 20 * 10**25 if n % 2 else -(n % 20))),
    "small": jsonl(rows(12, groups=lambda n: f"g{n % 4}")),
    "two": jsonl(rows(10, groups=lambda n: f"g{n % 2}")),
    "dupes": jsonl(
        [
            {"id": "a", "question": "Can  Order 1 SHIP?", "answer": "yes", "entity": "x"},
            {"id": "b", "question": "can order 1 ship?", "answer": "yes", "entity": "y"},
            {"id": "c", "question": "other", "answer": "yes", "entity": "z"},
        ]
    ),
    "folding": jsonl(
        [
            {"id": "a", "question": "Straße", "answer": "yes", "entity": "x"},
            {"id": "b", "question": "STRASSE", "answer": "yes", "entity": "y"},
            {"id": "c", "question": "ǅ ǆ", "answer": "yes", "entity": "z"},
        ]
    ),
    "conflict": jsonl(
        [
            {"id": "a", "question": "Same?", "answer": "yes", "entity": "x"},
            {"id": "b", "question": "same?", "answer": "no", "entity": "y"},
        ]
    ),
    "bad-group": jsonl(
        [
            {"id": "a", "question": "q1", "answer": "yes", "entity": 2.5},
            {"id": "b", "question": "q2", "answer": "yes", "entity": "x"},
        ]
    ),
}

mappings = {
    "plain": {"input_field": "question", "target_field": "answer", "group_field": "entity"},
    "dpo": {
        "input_field": "question",
        "target_field": "answer",
        "group_field": "entity",
        "rejected_field": "worse",
    },
    "json": {
        "input_field": "question",
        "target_field": "payload",
        "group_field": "entity",
        "metric": "json_match",
    },
    "json-text": {
        "input_field": "question",
        "target_field": "payload_text",
        "group_field": "entity",
        "metric": "json_match",
        "rejected_field": "worse",
    },
    "nested": {"input_field": "question", "target_field": "answer", "group_field": "payload.n"},
}
fractions = [
    {},
    {"train_fraction": 0.5, "dev_fraction": 0.25},
    {"train_fraction": 0.1, "dev_fraction": 0.1},
    {"train_fraction": 0.7, "dev_fraction": 0.2999},
    {"train_fraction": 0.333333333333, "dev_fraction": 0.333333333333},
]
seeds = [None, "faraday-v1", "ß☃"]
# The hand-written fixtures only carry the plain mapping's fields.
PLAIN_ONLY = {"dupes", "folding", "conflict", "bad-group"}

with tempfile.TemporaryDirectory(prefix="gen-dataset-") as scratch:
    store_dir = Path(scratch)
    store = SourceStore(store_dir / "sources")
    out = []
    for name, content in fixtures.items():
        source = store_dir / f"{name}.jsonl"
        source.write_text(content, encoding="utf-8")
        spec = SourceSpec(
            name="orders",
            kind="erp_jsonl",
            path=str(source),
            evidence_kind="synthetic",
            policy={
                "tenant": "demo",
                "project": "claims",
                "principals": ["ops"],
                "allowed_uses": ["training", "evaluation"],
                "rights_ref": "contract-7",
                "approved_by": "legal",
            },
        )
        try:
            snapshot = store.snapshot(spec)
        except ValueError as error:
            out.append(
                {"name": name, "content": content, "snapshot_error": str(error), "builds": []}
            )
            continue
        builds = []
        for mapping_name, mapping in mappings.items():
            if name in PLAIN_ONLY and mapping_name != "plain":
                continue
            for fraction in fractions[: 1 if name in PLAIN_ONLY else None]:
                for seed in seeds[: 1 if name in PLAIN_ONLY else None]:
                    body = {"name": f"{name}-{mapping_name}", "snapshot_ids": [snapshot["id"]]}
                    body |= mapping | fraction | ({} if seed is None else {"split_seed": seed})
                    entry = {"body": body}
                    try:
                        model = DatasetSpec.model_validate(body)
                        manifest = store.build(model, auto_split="split_seed" not in body)
                    except ValueError as error:
                        entry["error"] = str(error)
                    else:
                        entry |= {
                            "id": manifest["id"],
                            "counts": manifest["counts"],
                            "group_counts": manifest["group_counts"],
                            "files": manifest["files"],
                            "split_seed": manifest["spec"]["split_seed"],
                            "train_fraction": manifest["spec"]["train_fraction"],
                        }
                    builds.append(entry)
        out.append({"name": name, "content": content, "snapshot": snapshot["id"], "builds": builds})
with open(sys.argv[1], "w") as handle:
    json.dump(out, handle, ensure_ascii=False, sort_keys=True)
print(
    len(out),
    sum(len(f["builds"]) for f in out),
    sum(1 for f in out for b in f["builds"] if "error" in b),
)
