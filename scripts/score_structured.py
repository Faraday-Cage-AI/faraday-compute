"""Rescore synthetic GPU receipts locally. Requires tiktoken for visible text pricing."""

import argparse
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path

from faraday_compute.efficiency.ledger import Evidence, Measurement, Reference
from faraday_compute.efficiency.structured import LABELS, encode, stream
from faraday_compute.efficiency.traffic_cli import Case, matches


def check(valid):
    if not valid:
        raise ValueError("Check replay schedule, hashes, outputs and held-out partitions")


def percentile(values, q):
    return sorted(values)[math.ceil(len(values) * q) - 1]


def output_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def gz(path):
    with gzip.open(path) as f:
        return json.load(f)


def sha(x):
    return hashlib.sha256(x.encode()).hexdigest()


def historical(path, data):
    with path.open(newline="") as f:
        rows = list(csv.DictReader(f))
    # Independently verify the original labels against the source fields.
    check([x["id"] for x in rows] == data["ids"] and len({x["id"] for x in rows}) == len(rows))
    for x in rows:
        expected = x["QA"] in ("A", "B") and int(x["stock"]) - int(x["reserved"]) >= int(
            x["quantity"]
        )
        check(x["expected"] == ("ship" if expected else "hold"))
        fields = dict(part.split() for part in x["raw_prompt"].splitlines()[-1].split(" | "))
        check(
            fields
            == {
                "Stock": x["stock"],
                "Order": x["quantity"],
                "Reserved": x["reserved"],
                "QA": x["QA"],
            }
        )
    cases = [Case("release", x["raw_prompt"], x["expected"], 8, 0) for x in rows]
    check(data["input_digest"] == sha(json.dumps([(t.kind, t.prompt) for t in cases])))
    digest = sha(json.dumps([(x["id"], x["raw_prompt"], x["expected"]) for x in rows]))
    times = [i / 32 for i in range(len(rows))]
    refs = []
    for short, name in [("luna", "gpt-6-luna"), ("haiku", "claude-haiku-5-5")]:
        if short not in rows[0]:
            continue
        ok = [matches(task, row[short]) for task, row in zip(cases, rows, strict=True)]
        latencies = [float(row[short + "_latency_ms"]) for row in rows]
        refs.append(
            Reference(
                model=name,
                digest=digest,
                requests=len(cases),
                correct=sum(ok),
                unsafe=sum(
                    x["expected"] == "hold" and x[short].strip().lower() == "ship" for x in rows
                ),
                usd=math.fsum(float(x[short + "_usd"]) for x in rows),
                p50_ms=percentile(latencies, 0.5),
                p95_ms=percentile(latencies, 0.95),
            )
        )
    return digest, times, cases, len(rows) / 32, refs


def historical_split(filename, count):
    if filename == "raw.json.gz" and count == 64:
        return "frontier-64"
    if filename == "stress.json.gz" and count == 512:
        return "stress-512"
    raise ValueError("Unexpected historical filename or row count")


def grade(name, path, meta, seen, encoding, matched):
    data = gz(path)
    refs = []
    if "window" in data:
        shape, rate, seconds, seed = data["window"]
        traffic = f"{shape}-{rate}"
        offsets, cases = stream(*data["window"])
        digest = sha(
            json.dumps(
                [
                    (t, x.tenant, x.kind, x.prompt, x.answer)
                    for t, x in zip(offsets, cases, strict=True)
                ]
            )
        )
        check(data["digest"] == digest)
    else:
        digest, offsets, cases, seconds, refs = historical(matched, data)
        traffic = historical_split(path.name, len(cases))
    stats = {}
    latencies = []
    counts = [0, 0, 0, 0]
    symbols = 0
    last = 0
    for x, t, entry in zip(cases, offsets, data["rows"], strict=True):
        finished, text, n = entry
        check(sha(x.prompt) not in seen)
        check(last <= finished <= data["elapsed"] and finished >= t)
        last = finished
        check(n == len(encode(x.kind, x.prompt).features))
        symbols += 4 * n
        ok = matches(x, text)
        unsafe = x.kind in LABELS and not ok and text == LABELS[x.kind][1]
        record = stats.setdefault(x.kind, dict(requests=0, correct=0, unsafe=0))
        record["requests"] += 1
        record["correct"] += int(ok)
        record["unsafe"] += int(unsafe)
        latencies.append(1000 * (finished - t))
        for i, field in enumerate((x.prompt, text)):
            tokens = len(encoding.encode_ordinary(field))
            counts[i] += tokens
            if ok:
                counts[i + 2] += tokens
    check(data["elapsed"] >= seconds and len(cases) > 0)
    score = Measurement(
        model=name,
        traffic=traffic,
        digest=digest,
        requests=len(cases),
        correct=sum(x["correct"] for x in stats.values()),
        unsafe=sum(x["unsafe"] for x in stats.values()),
        tasks=stats,
        input_tokens=counts[0],
        output_tokens=counts[1],
        correct_input=counts[2],
        correct_output=counts[3],
        model_tokens=symbols,
        padded_tokens=data["padded"] * 4,
        seconds=data["elapsed"],
        busy_s=data["busy"],
        startup_s=meta["load_s"] + meta["warm_s"],
        fit_s=meta["fit_s"],
        p50_ms=percentile(latencies, 0.5),
        p95_ms=percentile(latencies, 0.95),
    )
    return score, refs


def main():
    import tiktoken

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--hourly", type=float, required=True)
    parser.add_argument("--gpu", required=True)
    parser.add_argument("--orders", type=Path)
    parser.add_argument("--stress", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    enc = tiktoken.get_encoding("o200k_base")
    rows = []
    matched_references = {}
    manifest = []
    overloads = {}
    for folder in sorted(args.root.iterdir()):
        if not (folder / "done").is_file():
            continue
        meta = json.loads((folder / "meta.json").read_text())
        m = folder.name.removesuffix("-refit")
        check(folder.name == (m + "-refit" if meta.get("refit", False) else m))
        check(m in ("4b", "8b", "14b", "23b"))
        model = ("luciole-" if m == "23b" else "qwen3-") + folder.name
        for failed in sorted(folder.glob("*.overload")):
            overloads.setdefault(failed.stem, []).append(model)
        for file in sorted(folder.rglob("*")):
            if file.is_file():
                manifest.append((str(file.relative_to(args.root)), output_hash(file)))
        ids = gz(folder / "partitions.json.gz")
        seen = set(ids["train"] + ids["dev"])
        check(len(seen) == meta["fit"]["train"] + meta["fit"]["development"])
        for file in sorted(folder.glob("*.json.gz")):
            if file.name == "partitions.json.gz":
                continue
            matched = {"raw.json.gz": args.orders, "stress.json.gz": args.stress}.get(file.name)
            if file.name in ("raw.json.gz", "stress.json.gz") and not matched:
                raise ValueError("Missing corresponding historic results CSV")
            row, current = grade(model, file, meta, seen, enc, matched)
            if current:
                check(matched_references.setdefault(row.digest, current) == current)
            rows.append(row)
            print(
                row.model, row.traffic, row.correct, row.requests, row.unsafe, round(row.p95_ms, 2)
            )
    evidence = Evidence(
        tenant=args.tenant,
        evidence_kind="synthetic-structured-v1",
        gpu=args.gpu,
        gpu_hour=args.hourly,
        rows=sorted(rows, key=lambda r: (r.traffic != "orders-384", r.traffic)),
        overloaded=overloads,
        references=[r for group in matched_references.values() for r in group],
        receipts=sha(json.dumps(manifest)),
    )
    args.output.write_text(evidence.model_dump_json(indent=2) + "\n")


if __name__ == "__main__":
    main()
