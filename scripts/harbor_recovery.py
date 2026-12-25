"""Matched synthetic telescope failures for supervised and reward training.

A target is atomic across splits. Both displays contain the same observations.
The second display presents arithmetic on already visible durations. The
reservation result only arrives after requesting that site.
"""

import argparse
import json
import random
from pathlib import Path

from faraday_compute.environment_data import EnvironmentStore, group_partition
from faraday_compute.environment_models import EnvironmentImport, EnvironmentSpec
from faraday_compute.source_data import jsonl

MODES = ("direct", "retry", "short", "both_taken")
SPLIT_TARGETS = {"train": 80, "dev": 8, "test": 16}
REVIEW = "synthetic:observatory-recovery-v2"


def clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def display(visible, need, show_margin):
    if not show_margin:
        return visible
    return [{**slot, "spare_minutes": slot["minutes"] - need} for slot in visible]


def classify(task):
    calls = task["calls"]
    if calls[1]["result"]["status"] == "confirmed":
        return "direct"
    if len(calls) == 2:
        return "short"
    return "both_taken" if calls[2]["result"]["status"] == "taken" else "retry"


def rows(spec, seed):
    rng = random.Random(seed)
    refs = iter(rng.sample(range(100000, 1000000), sum(SPLIT_TARGETS.values()) * 8))
    targets = {key: [] for key in SPLIT_TARGETS}
    for index in rng.sample(range(1000, 9900), 2000):
        group = f"field-{index:04d}"
        split = group_partition(spec, group)
        if len(targets[split]) < SPLIT_TARGETS[split]:
            targets[split].append(group)
        if all(len(targets[k]) == n for k, n in SPLIT_TARGETS.items()):
            break
    else:
        raise ValueError("Insufficient independent groups")
    examples = []
    for names in targets.values():
        for i, group in enumerate(names):
            need = rng.randrange(12, 31)
            start = rng.randrange(65, 180)
            sites = ["East", "West"][:: 1 if i % 2 == 0 else -1]
            first = dict(site=sites[0], start=clock(start), minutes=need + rng.randrange(6))
            backup = dict(site=sites[1], start=clock(start + 40), minutes=need + (i // 2) % 6)
            for mode in MODES:
                second = backup if mode != "short" else {**backup, "minutes": need - 1}
                for show_margin in (False, True):
                    ref = f"obs-{next(refs)}"
                    calls = [
                        dict(
                            name="windows",
                            description="List tonight's windows for this target, earliest first.",
                            arguments={},
                            result=display([first, second], need, show_margin),
                        )
                    ]
                    answer = "defer"
                    for index, slot in enumerate((first, second)):
                        if slot["minutes"] < need:
                            continue
                        taken = mode == "both_taken" or (index == 0 and mode != "direct")
                        calls.append(
                            dict(
                                name="reserve",
                                description="Try to book one site. A window can be taken.",
                                arguments={"site": slot["site"]},
                                result={"status": "taken" if taken else "confirmed"},
                            )
                        )
                        if not taken:
                            answer = slot["site"]
                            break
                    examples.append(
                        dict(
                            id=ref,
                            group=group,
                            input=(
                                f"{ref}: Observe {group} for {need} continuous minutes. "
                                "Read windows. Try sites that fit in time order until confirmed. "
                                "Return East or West if booked, otherwise defer."
                            ),
                            calls=calls,
                            expected=answer,
                            metric="exact_match",
                            review_ref=REVIEW,
                            approved=True,
                        )
                    )
    rng.shuffle(examples)
    return examples


def build(tenant, project, seed):
    spec = EnvironmentSpec(
        name="night-shift-recovery",
        evidence_kind="synthetic",
        source_ref=f"synthetic://faraday/observatory/v2/{seed}",
        split_seed=f"night-shift-v2-{seed}",
        policy=dict(
            tenant=tenant,
            project=project,
            principals=["synthetic-fixture"],
            approved_by="synthetic-fixture",
            rights_ref="Generated telescope scheduling examples only",
            allowed_uses=["training", "evaluation"],
        ),
    )
    content = jsonl(rows(spec, seed)).decode()
    package = EnvironmentImport.model_validate({**spec.model_dump(mode="json"), "content": content})
    info, files = EnvironmentStore.prepare_environment(spec, content)
    if info["counts"] != {key: 8 * n for key, n in SPLIT_TARGETS.items()}:
        raise ValueError("Unexpected split sizes")
    return package.model_dump(mode="json", exclude_none=True), files


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument("--tenant", default="synthetic")
    parser.add_argument("--project", default="observatory")
    parser.add_argument("output", type=Path)
    opts = parser.parse_args()
    package, _ = build(opts.tenant, opts.project, opts.seed)
    with opts.output.open("x") as out:
        json.dump(package, out)
