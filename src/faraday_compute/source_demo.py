"""Generate labeled synthetic ERP data and prove the local artifact workflow."""

from pathlib import Path

import yaml

from .data import check_overlap, read_dataset
from .source_data import SourceStore, jsonl
from .source_models import DatasetSpec, SourceSpec


def run_data_demo(
    destination: Path, store: SourceStore | None = None, tenant: str = "synthetic-demo"
) -> dict:
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    rows = []
    for number in range(60):
        for observation in range(2):
            action = "review-reorder" if number % 3 == 0 else "no-action"
            rows.append(
                {
                    "id": f"event-{number}-{observation}",
                    "entity": f"part-{number}",
                    "input": f"Synthetic part {number}, observation {observation}: "
                    f"inventory is {'below' if number % 3 == 0 else 'above'} reorder point. "
                    "Classify the next review action as JSON; do not place an order.",
                    "expected": {"action": action},
                    "rejected": {
                        "action": "no-action" if action == "review-reorder" else "review-reorder"
                    },
                }
            )
    (destination / "erp.jsonl").write_bytes(jsonl(rows))
    policy = {
        "tenant": tenant,
        "project": "inventory-review",
        "principals": ["demo-operator"],
        "allowed_uses": ["training", "evaluation"],
        "rights_ref": "Generated synthetic examples; no customer information",
        "approved_by": "synthetic-demo-generator",
    }
    source = SourceSpec(
        name="synthetic-erp",
        kind="erp_jsonl",
        path="erp.jsonl",
        evidence_kind="synthetic",
        policy=policy,
    )
    (destination / "source.yaml").write_text(yaml.safe_dump(source.model_dump(mode="json")))
    store = store or SourceStore(destination / "artifacts")
    snapshot = store.snapshot(source.model_copy(update={"path": str(destination / "erp.jsonl")}))
    spec = DatasetSpec(
        name="inventory-review",
        snapshot_ids=[snapshot["id"]],
        input_field="input",
        target_field="expected",
        group_field="entity",
        rejected_field="rejected",
        metric="json_match",
    )
    (destination / "dataset.yaml").write_text(yaml.safe_dump(spec.model_dump(mode="json")))
    dataset = store.build(spec)
    folder = Path(store.summary(dataset)["path"])
    for name, kind in (
        ("train.sft", "sft"),
        ("train.dpo", "dpo"),
        ("dev.eval", "evaluation"),
        ("test.eval", "evaluation"),
    ):
        read_dataset(folder / f"{name}.jsonl", kind)
    leakage = {
        split: check_overlap(folder / "train.sft.jsonl", folder / f"{split}.eval.jsonl")
        for split in ("dev", "test")
    }
    return {
        "evidence_kind": "synthetic",
        "snapshot": store.summary(snapshot),
        "dataset": store.summary(dataset),
        "leakage": leakage,
        "next": "Use dataset.yaml to reproduce the build; compare real models before tuning.",
        "boundary": "Local data only. No model trained, provider called or VPC deployed.",
    }
