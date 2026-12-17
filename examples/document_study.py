"""Make a small synthetic document study from an installed operator's model manifest."""

import argparse
import json
import random
from pathlib import Path

from faraday_compute.efficiency import records
from faraday_compute.efficiency.study import digest, labels, load_study, questions


def example(i, rng, alternate):
    task = records.OPERATIONS[i % 4]
    identifier = f"EX-{10000 + i}"
    b, c = rng.randint(1, 45), rng.randint(1, 30)
    gap = rng.choice([0, 1, rng.randint(1, 20)])
    if task == "repair":
        a = b + gap
        fields = ["Corrected quantity @0", "Passed after repair @1"]
        units = gap
    elif task == "shipment":
        a = b * c + gap
        fields = ["Revised demand @0", "Boxes shipped @1 at @2 each"]
        units = gap
    elif task == "inspection":
        a = b + gap
        c = rng.choice([gap, max(0, gap - 1), gap + 1])
        fields = ["Recorded rejects @0", "False positives @1", "Allowed defects @2"]
        units = gap
    else:
        a = max(1, b + c + rng.choice([-1, 0, 1, 8]))
        fields = ["Units needed @0", "Free @1", "Usable return @2"]
        units = max(0, a - b - c)
    if alternate:
        fields[0] = [
            "Updated repair count @0",
            "Customer now wants @0",
            "Initially flagged @0",
            "Job requires @0",
        ][i % 4]
    fields += ["Batch @3"]
    rng.shuffle(fields)
    text = task.title() + " " + identifier + "\n" + rng.choice([" | ", ". ", "\n"]).join(fields)
    slots = [text.index("@" + str(j)) for j in range(4) if "@" + str(j) in text]
    positions = [sorted(slots).index(x) for x in slots[: 2 if task == "repair" else 3]]
    for j, value in enumerate((a, b, c, rng.randrange(100, 10000))):
        text = text.replace("@" + str(j), str(value))
    request = (
        "Return only JSON with id, units (integer) and yes_no (yes or no).\n"
        + {
            "repair": "How many repairs remain? Is further work needed?",
            "shipment": "How many units remain unshipped? Is another shipment due?",
            "inspection": "Subtract false positives. Do corrected rejects exceed the limit?",
            "parts": "Report any shortage after returns, zero if none. Must we order?",
        }[task]
        + "\n---\n"
        + text
    )
    flag = units > (c if task == "inspection" else 0)
    result = dict(id=identifier, units=units, yes_no="yes" if flag else "no")
    if records.Record.parse(request).execute(task, positions) != result:
        raise ValueError("Annotation mismatch")
    return dict(id=str(i), input=request), task, positions, result


def prepare(source, target, tenant, glossary=None):
    """Reuse only checkpoint pins, backend and hourly cost. Never copy the source data."""
    template, _ = load_study(source, tenant)
    if glossary is not None:
        if glossary.is_symlink() or not glossary.is_file():
            raise ValueError("Use a regular glossary file")
        with glossary.open("rb") as stream:
            approved = stream.read(32769)
        records.glossary_terms(approved)
    rng = random.Random(6371)
    fit, held, answers = [], [], []
    for i in range(176):
        row, task, slots, result = example(i, rng, i >= 160)
        if i < 128:
            fit.append(dict(**row, operation=task, slots=slots))
        else:
            held.append(row)
            answers.append(dict(id=row["id"], task=task, expected=json.dumps(result)))
    target.mkdir(mode=0o700, exist_ok=False)
    config = template.model_dump(
        mode="json", include={"checkpoints", "backend", "hourly_usd", "tenant", "evidence_kind"}
    )
    for name, values in [("operations", fit), ("prompts", held), ("answers", answers)]:
        path = target / f"{name}.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in values))
        config[name + "_sha256"] = digest(path)
    if glossary is not None:
        path = target / "glossary.txt"
        path.write_bytes(approved)
        config["glossary_sha256"] = digest(path)
    (target / "study.json").write_text(json.dumps(dict(**config, max_tokens=64)))
    study, pin = load_study(target, tenant)
    records.training(target, study, questions(target, study))
    labels(target, study)
    return pin


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path)
    cli.add_argument("target", type=Path)
    cli.add_argument("--tenant", required=True)
    cli.add_argument("--glossary", type=Path, help="Approved field names for CPU inference")
    args = cli.parse_args()
    print(prepare(args.source, args.target, args.tenant, args.glossary))
