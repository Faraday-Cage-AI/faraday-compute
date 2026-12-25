"""Record Python's answers for the evaluation port (FAR-79).

Run from the repository root:
    .venv/bin/python backend/internal/evaluation/testdata/gen_python_cases.py

Writes python_cases.json. Every expected value comes from the real Python
function: scoring, dataset loading, the evaluation loop (with a scripted clock
and scripted replies), the Mersenne Twister draws, the paired bootstrap, trial
charges, the final-test criteria, the checkpoint comparison and the release
gates. Nothing is computed here except test inputs. The seeds are fixed, so a
rerun writes the same file.
"""

import hashlib
import json
import math
import random
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

root = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(root / "src"))

from faraday_compute import checkpoint_comparison as cc  # noqa: E402
from faraday_compute import evaluator, release_gates  # noqa: E402
from faraday_compute import workflow_comparisons as wc  # noqa: E402
from faraday_compute import workflow_evaluations as we  # noqa: E402
from faraday_compute.store import Conflict  # noqa: E402

rng = random.Random(20261224)
out = {}


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


# --- score_answer ---------------------------------------------------------
def score_cases():
    texts = [
        "1",
        "1.0",
        "1e0",
        "10",
        "1E1",
        "-0",
        "0",
        "-0.0",
        "0.0",
        "true",
        "false",
        "null",
        "NaN",
        "Infinity",
        "-Infinity",
        "[]",
        "{}",
        "[1,2]",
        "[ 1 , 2 ]",
        "[2,1]",
        '"a"',
        '"\\u0061"',
        '"\\ud800"',
        '"\\ud801"',
        '"\\ud83d\\ude00"',
        '"\\ud83d"',
        '"\U0001f600"',
        '{"a":1,"b":2}',
        '{"b":2,"a":1}',
        '{"a":1,"a":2}',
        '{"a":2}',
        '{"a": 1.0}',
        '{"a":true}',
        '{"a":1}',
        "\t1\n",
        "\x1c1",
        "1 ",
        "01",
        "1.",
        ".5",
        "+1",
        "1e",
        "1e+",
        '{"a":}',
        "[1,]",
        '"a\tb"',
        '"a\\tb"',
        "'a'",
        "123456789012345678901234567890",
        "1e999",
        "-1e999",
        "1" * 4301,
        "9" * 4300,
        '[{"a":[1,{"b":null}]}]',
        '[{"a":[1,{"b":null}]}]  ',
        "\ufeff1",
        "tru",
        "nul",
        "[1] [2]",
        '{"k":"v"}\n',
        "1\x00",
        '{"a":NaN}',
        '{"a":NaN}',
        "-NaN",
        "Infinity ",
        "0.1",
        "0.10",
        "1e-5",
        "0.00001",
        "100",
        "1e2",
        "1E2",
        "1.5e3",
        "1500",
    ]
    cases = []
    for metric in ("exact_match", "contains", "json_match"):
        for a in texts:
            for e in texts[::7] + ["1", '{"a":1}', "[1,2]", "x"]:
                cases.append((metric, a, e))

    # random structured values written in different styles
    def value(depth=0):
        r = rng.random()
        if depth > 3 or r < 0.5:
            return rng.choice(
                [0, 1, -1, 2, 10, 1.5, 0.1, 1e21, True, False, None, "", "a", "é", "a b", 3.0]
            )
        if r < 0.75:
            return [value(depth + 1) for _ in range(rng.randrange(4))]
        return {rng.choice("abcd"): value(depth + 1) for _ in range(rng.randrange(4))}

    for _ in range(300):
        v = value()
        styles = [
            json.dumps(v),
            json.dumps(v, indent=2),
            json.dumps(v, sort_keys=True, separators=(",", ":")),
            json.dumps(v, ensure_ascii=False),
        ]
        other = value() if rng.random() < 0.5 else v
        cases.append(("json_match", rng.choice(styles), json.dumps(other)))
    seen, result = set(), []
    for c in cases:
        if c in seen:
            continue
        seen.add(c)
        try:
            want = evaluator.score_answer(*c[1:], c[0])
        except RecursionError:
            continue
        result.append({"metric": c[0], "actual": c[1], "expected": c[2], "want": want})
    return result


out["score"] = score_cases()


# --- load_cases -----------------------------------------------------------
def load_case(text, metric="exact_match", maximum=100, sha_override=None, raw=None):
    data = raw if raw is not None else text.encode()
    digest = sha_override or hashlib.sha256(data).hexdigest()
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "d.jsonl"
        path.write_bytes(data)
        try:
            cases = evaluator.load_cases(path, digest, maximum, metric)
            want = {"ok": True, "cases": [[c["id"], c["input"], c["expected"]] for c in cases]}
        except (ValueError, json.JSONDecodeError) as exc:
            app = type(exc) is ValueError
            want = {"ok": False, "message": str(exc) if app else ""}
    return {
        "text": data.decode("utf-8", "surrogateescape").encode("utf-8", "surrogateescape").hex(),
        "sha256": digest,
        "metric": metric,
        "max": maximum,
        "want": want,
    }


def row(i, inp="q", exp="a"):
    return json.dumps({"id": f"c{i}", "input": f"{inp}{i}", "expected": f"{exp}{i}"})


loads = [
    load_case(row(1) + "\n" + row(2) + "\n"),
    load_case(row(1) + "\n\n  \n" + row(2)),
    load_case(row(1) + "\r\n" + row(2) + "\r" + row(3)),
    load_case(row(1) + "\x0b" + row(2) + "\x0c" + row(3) + "\x1c" + row(4) + "\x85" + row(5)),
    load_case("\n".join(row(i) for i in range(10)), maximum=3),
    load_case(""),
    load_case("\n\n"),
    load_case(row(1), sha_override="0" * 64),
    load_case(json.dumps({"id": "a", "input": "b"})),
    load_case(json.dumps({"id": "a", "input": "b", "expected": "c", "x": "d"})),
    load_case(json.dumps({"id": "a", "input": "b", "expected": 5})),
    load_case(json.dumps({"id": "a", "input": "  ", "expected": "c"})),
    load_case(json.dumps({"id": "a", "input": "b", "expected": "\x1c"})),
    load_case(json.dumps({"id": "", "input": "b", "expected": "c"})),
    load_case(json.dumps([1, 2, 3])),
    load_case("not json"),
    load_case(row(1) + "\n" + row(1)),
    load_case(json.dumps({"id": "a", "input": "b", "expected": '{"x":1}'}), "json_match"),
    load_case(json.dumps({"id": "a", "input": "b", "expected": "nope"}), "json_match"),
    load_case(json.dumps({"id": "a", "input": "b", "expected": "nope"}), "exact_match"),
    load_case("", raw=b"\xff\xfe"),
    load_case("", raw=b'{"id":"a","input":"b","expected":"c"}\n\xff'),
    load_case(json.dumps({"id": "é", "input": "ü", "expected": "ñ"}, ensure_ascii=False)),
    load_case(json.dumps({"id": "a", "input": "x\u2028y", "expected": "c"}, ensure_ascii=False)),
    load_case(json.dumps({"id": "a", "input": "x\u2028y", "expected": "c"})),
    load_case(row(1) + "\n" + json.dumps({"id": "a", "input": "b", "expected": "c"})[:-3]),
]
out["load"] = loads


# --- evaluate -------------------------------------------------------------
class Script:
    def __init__(self, steps):
        self.steps, self.n, self.t = steps, 0, 0.0

    def __call__(self):
        self.t += self.steps[self.n % len(self.steps)]
        self.n += 1
        return self.t


def chat(content, finish="stop", usage=(5, 3), **extra):
    reply = {
        "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": content}}]
    }
    if usage is not None:
        reply["usage"] = {"prompt_tokens": usage[0], "completion_tokens": usage[1]}
    reply.update(extra)
    return json.dumps(reply)


def run_evaluate(name, rows, replies, **params):
    steps = params.pop("steps", [0.013, 0.007, 0.021, 0.004])
    text = "\n".join(json.dumps(r) for r in rows) + "\n"
    digest = sha(text)
    by_input = {r["input"]: replies.get(r["id"]) for r in rows}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "d.jsonl"
        path.write_text(text)

        def one(spec):
            if spec is None:
                return {}
            if "raw" in spec:
                return json.loads(spec["raw"])
            kind = spec["error"]
            if kind == "timeout":
                raise TimeoutError("slow")
            if kind == "oserror":
                raise OSError("down")
            if kind == "valueerror":
                raise ValueError("bad")
            if kind == "badjson":
                raise json.JSONDecodeError("x", "", 0)
            raise evaluator.EvaluationFailure(kind.split(":", 1)[1], "scripted")

        def completion(body):
            if isinstance(body, list):
                specs = [by_input[b["messages"][0]["content"]] for b in body]
                if any(s and "short" in s for s in specs):
                    return [one(s) for s in specs][:-1]
                return [one(s) for s in specs]
            return one(by_input[body["messages"][0]["content"]])

        with mock.patch.object(evaluator.time, "perf_counter", Script(steps)):
            report = evaluator.evaluate(
                path, digest, "http://x", "m", "", completion=completion, **params
            )
    return {
        "name": name,
        "dataset": text,
        "sha256": digest,
        "params": params,
        "steps": steps,
        "replies": replies,
        "want": report,
    }


def eval_rows(n, expected="yes"):
    return [
        {"id": f"c{i}", "input": f"prompt {'x' * (i * 3 % 17)} {i}", "expected": expected}
        for i in range(n)
    ]


R = {}
evaluations = []
ok = {"raw": chat("yes")}
bad = {"raw": chat("no")}
rows5 = eval_rows(5)
evaluations.append(run_evaluate("all pass", rows5, {r["id"]: ok for r in rows5}))
evaluations.append(
    run_evaluate("one wrong", rows5, {**{r["id"]: ok for r in rows5}, "c2": bad}, min_score=0.9)
)
evaluations.append(
    run_evaluate(
        "one wrong lax bar", rows5, {**{r["id"]: ok for r in rows5}, "c2": bad}, min_score=0.8
    )
)
evaluations.append(
    run_evaluate(
        "every failure kind",
        eval_rows(14),
        {
            "c0": {"raw": chat("yes", finish="length")},
            "c1": {"raw": chat("yes", finish="tool_calls")},
            "c2": {"raw": chat("yes", finish="content_filter")},
            "c3": {"raw": chat("yes", finish="weird")},
            "c4": {"raw": chat("   ")},
            "c5": {"raw": json.dumps({"choices": []})},
            "c6": {"raw": json.dumps({"choices": [1]})},
            "c7": {"raw": chat("yes", usage=None)},
            "c8": {"raw": json.dumps({"usage": {"prompt_tokens": True}, "choices": []})},
            "c9": {"raw": json.dumps([1])},
            "c10": {"error": "timeout"},
            "c11": {"error": "oserror"},
            "c12": {"error": "badjson"},
            "c13": {"error": "failure:length_limit"},
        },
        min_score=0.5,
    )
)
messages = [
    {"role": "assistant", "content": "yes", "tool_calls": [{"id": "1"}]},
    {"role": "assistant", "content": "yes", "tool_calls": []},
    {"role": "assistant", "content": "yes", "tool_calls": None},
    {"role": "assistant", "content": "yes", "function_call": {"name": "f"}},
    {"role": "assistant", "content": "yes", "function_call": None},
    {"role": "assistant", "content": "yes", "refusal": "no"},
    {"role": "assistant", "content": "yes", "refusal": ""},
    {"role": "assistant", "content": "yes", "refusal": None},
    {"role": "user", "content": "yes"},
    {"content": "yes"},
    {"role": "assistant", "content": None},
    {"role": "assistant", "content": 5},
    {"role": "assistant"},
    "text",
]
evaluations.append(
    run_evaluate(
        "message shapes",
        eval_rows(len(messages)),
        {
            f"c{i}": {"raw": json.dumps({"choices": [{"finish_reason": "stop", "message": m}]})}
            for i, m in enumerate(messages)
        },
        min_score=0.1,
    )
)
usages = [
    {"prompt_tokens": 5, "completion_tokens": 3},
    {"prompt_tokens": 0, "completion_tokens": 3},
    {"prompt_tokens": 5},
    {},
    {"prompt_tokens": -1, "completion_tokens": 3},
    {"prompt_tokens": 5.0, "completion_tokens": 3},
    {"prompt_tokens": "5", "completion_tokens": 3},
    {"prompt_tokens": None, "completion_tokens": 3},
    [],
    "x",
    None,
]
evaluations.append(
    run_evaluate(
        "usage shapes",
        eval_rows(len(usages)),
        {
            f"c{i}": {
                "raw": json.dumps(
                    {
                        "usage": u,
                        "choices": [
                            {
                                "finish_reason": "stop",
                                "message": {"role": "assistant", "content": "yes"},
                            }
                        ],
                    }
                )
            }
            for i, u in enumerate(usages)
        },
        min_score=0.1,
    )
)
for metric, expected, answers in [
    ("contains", "yes", ["xx yes xx", "no", " yes "]),
    ("json_match", '{"a":1}', ['{"a": 1}', '{"a":1.0}', "x"]),
    ("exact_match", "yes", [" yes\n", "Yes", "yes!"]),
]:
    rows = eval_rows(len(answers), expected)
    evaluations.append(
        run_evaluate(
            "metric " + metric,
            rows,
            {f"c{i}": {"raw": chat(a)} for i, a in enumerate(answers)},
            metric=metric,
            min_score=0.3,
        )
    )
rows = eval_rows(11)
for width in (2, 4, 32):
    evaluations.append(
        run_evaluate(
            f"batch {width}",
            rows,
            {r["id"]: ok for r in rows},
            batch_size=width,
            steps=[0.011, 0.0049, 0.0161],
        )
    )
evaluations.append(
    run_evaluate(
        "batch with a failing group",
        rows,
        {**{r["id"]: ok for r in rows}, "c3": {"error": "timeout"}},
        batch_size=4,
        min_score=0.5,
    )
)
evaluations.append(
    run_evaluate(
        "batch short reply",
        rows,
        {**{r["id"]: ok for r in rows}, "c6": {"short": True, "raw": chat("yes")}},
        batch_size=3,
        min_score=0.5,
    )
)
big = [
    {"id": f"c{i}", "input": "z" * (1500 if i % 5 == 0 else 100) + str(i), "expected": "yes"}
    for i in range(23)
]
evaluations.append(
    run_evaluate("batch padding order", big, {r["id"]: ok for r in big}, batch_size=5)
)
evaluations.append(
    run_evaluate(
        "sample cap",
        eval_rows(9),
        {f"c{i}": ok for i in range(9)},
        max_samples=4,
    )
)
evaluations.append(
    run_evaluate(
        "unicode prompts",
        [
            {"id": f"c{i}", "input": p, "expected": "yes"}
            for i, p in enumerate(
                ["é" * 40, "x", "日本語" * 20, "😀" * 10, "a\tb\n" * 5, 'q"\\' * 9, "mm"]
            )
        ],
        {f"c{i}": ok for i in range(7)},
        batch_size=3,
    )
)
out["evaluate"] = evaluations

# --- random draws ---------------------------------------------------------
draws = []
for n in (1, 2, 3, 5, 20, 21, 31, 32, 33, 64, 100, 1000, 65535, 65536, 100000):
    r = random.Random(wc.SEED)
    draws.append({"n": n, "values": [r.randrange(n) for _ in range(3000)]})
out["randrange"] = draws

# --- Wilson bound and Decimal quotient ------------------------------------
out["lower_bound"] = [
    [p, c, we.group_lower_bound(p, c)] for c in range(1, 80) for p in range(0, c + 1)
]
quotients = []
for b in list(range(1, 70)) + [
    97,
    128,
    200,
    250,
    256,
    333,
    500,
    512,
    625,
    999,
    1000,
    1024,
    4096,
    65536,
]:
    for a in range(0, b + 1):
        if b <= 24 or a % 7 == 0 or a == b or a == b - 1:
            quotients.append([a, b, str(Decimal(a) / Decimal(b))])
out["quotient"] = quotients


# --- paired summary -------------------------------------------------------
def random_trials(groups, models, nones, passes):
    grouped = {}
    for g in range(groups):
        digest = sha(f"g{g}")
        grouped[digest] = {}
        for m in models:
            trials = []
            for _ in range(rng.choice([1, 2, 3])):
                passed = int(rng.random() < passes[m])
                ms = None if rng.random() < nones else round(rng.uniform(100, 9000), 3)
                charge = None if rng.random() < nones else round(rng.uniform(0, 0.02), 6)
                trials.append([passed, ms, charge])
            grouped[digest][m] = trials
    return grouped


paired = []
for name, groups, models, nones, passes, overheads in [
    ("two models", 30, ["a", "b"], 0.0, {"a": 0.5, "b": 0.7}, {"a": 0.001, "b": 0.0004}),
    (
        "three models",
        24,
        ["a", "b", "c"],
        0.0,
        {"a": 0.6, "b": 0.65, "c": 0.3},
        {"a": 0.0, "b": 0.002, "c": 0.001},
    ),
    ("too few groups", 19, ["a", "b"], 0.0, {"a": 0.5, "b": 0.7}, {"a": 0.001, "b": 0.001}),
    ("missing times", 25, ["a", "b"], 0.2, {"a": 0.5, "b": 0.7}, {"a": 0.001, "b": 0.001}),
    ("unknown overhead", 25, ["a", "b"], 0.0, {"a": 0.5, "b": 0.7}, {"a": None, "b": 0.001}),
    ("never passes", 22, ["a", "b"], 0.0, {"a": 0.0, "b": 0.9}, {"a": 0.001, "b": 0.001}),
    ("same behavior", 40, ["a", "b"], 0.0, {"a": 1.0, "b": 1.0}, {"a": 0.0, "b": 0.0}),
    ("many groups", 120, ["a", "b"], 0.0, {"a": 0.55, "b": 0.6}, {"a": 0.0005, "b": 0.0005}),
]:
    grouped = random_trials(groups, models, nones, passes)
    if name == "same behavior":
        for g in grouped.values():
            g["b"] = [list(t) for t in g["a"]]
        overheads = {"a": 0.0, "b": 0.0}
    tuples = {g: {m: [tuple(t) for t in ts] for m, ts in by.items()} for g, by in grouped.items()}
    result = wc.paired_summary(tuples, models[0], overheads)
    paired.append(
        {
            "name": name,
            "grouped": grouped,
            "baseline": models[0],
            "overheads": overheads,
            "want": result,
        }
    )
out["paired"] = paired


# --- trial charges and the whole comparison -------------------------------
def make_report(models, tasks, reps, requests, break_it=None):
    cases, evidence = [], []
    for t in range(tasks):
        for r in range(1, reps + 1):
            for m in models:
                cases.append(
                    {
                        "model": m,
                        "batch_id": f"b-{m}-{r}",
                        "task_id": f"t{t}",
                        "phase": "measured",
                        "repetition": r,
                        "requests": requests,
                        "passed": (ok := rng.random() < 0.7),
                        "status": "passed" if ok else "failed",
                        "elapsed_ms": round(rng.uniform(50, 3000), 2),
                    }
                )
                for _ in range(requests):
                    amount = rng.choice([0.001, "0.0020", 0.0003, "0.01", 1, "0"])
                    evidence.append(
                        {
                            "endpoint": m,
                            "batch_id": f"b-{m}-{r}",
                            "task_id": f"t{t}",
                            "phase": "measured",
                            "repetition": r,
                            "status": "completed",
                            "ledger_recorded": True,
                            "budget": {"recorded_charge_usd": amount, "held_usd": 0},
                        }
                    )
    report = {
        "comparison_metrics": {"attribution_known": True},
        "cases": cases,
        "request_evidence": evidence,
    }
    if break_it:
        break_it(report)
    return report


def charges_of(report):
    return [[k[0], k[1], k[2], v] for k, v in sorted(wc.trial_charges(report).items(), key=str)]


charge_cases = []
mutations = {
    "complete": None,
    "attribution unknown": lambda r: r["comparison_metrics"].update(attribution_known=False),
    "unsettled": lambda r: r["request_evidence"][3]["budget"].update(held_usd="0.5"),
    "no ledger": lambda r: r["request_evidence"][5].update(ledger_recorded=False),
    "blocked without ledger": lambda r: r["request_evidence"][5].update(
        ledger_recorded=False, status="blocked"
    ),
    "blocked with ledger": lambda r: r["request_evidence"][5].update(status="blocked"),
    "missing charge": lambda r: r["request_evidence"][2]["budget"].pop("recorded_charge_usd"),
    "boolean charge": lambda r: r["request_evidence"][2]["budget"].update(recorded_charge_usd=True),
    "negative charge": lambda r: r["request_evidence"][2]["budget"].update(recorded_charge_usd=-1),
    "text charge": lambda r: r["request_evidence"][2]["budget"].update(recorded_charge_usd="abc"),
    "no budget": lambda r: r["request_evidence"][4].update(budget=None),
    "empty budget": lambda r: r["request_evidence"][4].update(budget={}),
    "unknown case": lambda r: r["request_evidence"][4].update(task_id="nope"),
    "phase differs": lambda r: r["request_evidence"][4].update(phase="warmup"),
    "repetition differs": lambda r: r["request_evidence"][4].update(repetition=9),
    "missing request": lambda r: r["request_evidence"].pop(1),
    "extra request": lambda r: r["request_evidence"].append(dict(r["request_evidence"][0])),
    "status other": lambda r: r["request_evidence"][3].update(status="running"),
    "failed": lambda r: r["request_evidence"][3].update(status="failed"),
}
for name, mutation in mutations.items():
    report = make_report(["a", "b"], 3, 2, 2, mutation)
    charge_cases.append({"name": name, "report": report, "want": charges_of(report)})
out["charges"] = charge_cases


def run_compare(name, models, tasks, reps, unknown=(), included=(), overheads=None, unpair=None):
    report = make_report(models, tasks, reps, 1)
    groups = {f"t{t}": sha(f"group{t % max(1, tasks // 2)}") for t in range(tasks)}
    if unpair:
        unpair(report)
    measured = [c for c in report["cases"] if c.get("phase") == "measured"]
    expected = {(t, r) for t in groups for r in range(1, reps + 1)}
    state = None
    if any(
        {(c["task_id"], c.get("repetition")) for c in measured if c["model"] == m} != expected
        for m in models
    ) or any(
        type(c.get("passed")) is not bool or c["passed"] != (c["status"] == "passed")
        for c in measured
    ):
        state = "unpaired_trials"
    overheads = overheads or {m: 0.0005 for m in models}
    want = None
    if state is None:
        charges = wc.trial_charges(report)
        grouped = wc.defaultdict(lambda: wc.defaultdict(list))
        for case in sorted(measured, key=lambda c: (c["task_id"], c["repetition"], c["model"])):
            model = case["model"]
            timing = case.get("elapsed_ms")
            valid_time = type(timing) in {int, float} and math.isfinite(timing) and timing >= 0
            grouped[groups[case["task_id"]]][model].append(
                (
                    int(case["passed"]),
                    timing if valid_time else None,
                    0.0
                    if model in included
                    else None
                    if model in unknown
                    else charges.get((model, case["batch_id"], case["task_id"])),
                )
            )
        want = wc.paired_summary(grouped, models[0], overheads)
    return {
        "name": name,
        "models": models,
        "reps": reps,
        "groups": groups,
        "report": report,
        "unknown": sorted(unknown),
        "included": sorted(included),
        "overheads": overheads,
        "state": state,
        "want": want,
    }


def drop_case(report):
    report["cases"].pop(2)


def break_passed(report):
    case = report["cases"][1]
    case["status"] = "failed" if case["passed"] else "passed"


compare_whole = [
    run_compare("paired", ["a", "b"], 48, 2),
    run_compare("three", ["a", "b", "c"], 44, 1, overheads={"a": 0.0, "b": 0.001, "c": None}),
    run_compare("hosting included", ["a", "b"], 44, 1, included={"b"}),
    run_compare("unknown costs", ["a", "b"], 44, 1, unknown={"a"}),
    run_compare("few groups", ["a", "b"], 10, 2),
    run_compare("missing trial", ["a", "b"], 44, 1, unpair=drop_case),
    run_compare("status mismatch", ["a", "b"], 44, 1, unpair=break_passed),
]
out["compare_paired"] = compare_whole


# --- final-test criteria --------------------------------------------------
def assess_case(name, models, tasks, criteria, usable=True, costs=None, complete=None):
    record = {
        "id": "00000000-0000-0000-0000-000000000001",
        "digest": "d" * 64,
        "run_id": "run-1",
        "name": "rules",
        "environment_id": "e" * 64,
        "criteria": criteria,
        "cost_spec": {"spec": True} if costs is not None else None,
        "base_approval_digest": "b" * 64,
        "task_set": {
            "test_file_sha256": "t" * 64,
            "tasks": [{"id": t["id"], "group": t["group"], "tools": t["tools"]} for t in tasks],
        },
    }
    metrics, cases = [], []
    for m in models:
        metrics.append(
            {
                "model": m["name"],
                "complete": m.get("complete", True),
                "passed": sum(m["results"].values()),
                "planned_cases": len(m["results"]),
                "rollout_ms": {"p95": m.get("p95")},
            }
        )
        for task, passed in m["results"].items():
            cases.append(
                {"model": m["name"], "task_id": task, "passed": bool(passed), "phase": "measured"}
            )
    report = {
        "id": "run-1",
        "plan": {
            "evaluation_policy": {"id": record["id"], "digest": record["digest"]},
            "evidence_kind": "customer",
            "spec": {},
            "execution_contract": {"engine": "harbor"},
        },
        "comparison_metrics": {"rows": metrics},
        "cases": cases,
    }
    service = we.WorkflowEvaluations.__new__(we.WorkflowEvaluations)
    service.environments = SimpleNamespace(
        approval_digest=lambda plan: record["base_approval_digest"],
        artifacts=SimpleNamespace(
            load=lambda kind, ident: {"files": {"test.tasks.jsonl": "t" * 64}}
        ),
        eligibility=SimpleNamespace(inspect=lambda manifest, db: {"usable": usable}),
    )
    service.get = lambda identifier, db=None: record
    projection = {
        "rows": [
            {
                "endpoint": m["name"],
                "scenarios": [
                    {"name": "expected", "usd_per_passing_task": (costs or {}).get(m["name"])}
                ],
            }
            for m in models
        ]
    }
    with (
        mock.patch.object(we, "project", lambda spec, basis: projection),
        mock.patch.object(we, "cost_basis", lambda report, source: {"digest": "x"}),
        mock.patch.object(we.WorkflowCostSpec, "model_validate", staticmethod(lambda v: v)),
    ):
        result = service.assess(report, None)
    assert result["state"] == "assessed", result
    return {
        "name": name,
        "criteria": criteria,
        "tasks": record["task_set"]["tasks"],
        "metrics": [{**m, "cost": (costs or {}).get(m["model"])} for m in metrics],
        "cases": cases,
        "usable": usable,
        "has_costs": costs is not None,
        "want": result["rows"],
    }


def crit(**over):
    base = {
        "min_pass_rate": "0.8",
        "min_independent_groups": 3,
        "independence_ref": "reviewed by QA on 2026-12-01",
        "independence_reviewed": True,
    }
    base.update(over)
    return base


def tasks_for(n, groups, tools=("search", "email", "calendar")):
    return [
        {"id": sha(f"task{i}"), "group": sha(f"grp{i % groups}"), "tools": [tools[i % len(tools)]]}
        for i in range(n)
    ]


def results_for(
    tasks,
    fail=(),
):
    return {t["id"]: (0 if i in fail else 1) for i, t in enumerate(tasks)}


T = tasks_for(10, 5)
assessments = [
    assess_case("all pass", [{"name": "a", "results": results_for(T)}], T, crit()),
    assess_case(
        "below rate", [{"name": "a", "results": results_for(T, fail={0, 1, 2})}], T, crit()
    ),
    assess_case(
        "exactly at rate", [{"name": "a", "results": results_for(T, fail={0, 1})}], T, crit()
    ),
    assess_case(
        "two models",
        [
            {"name": "a", "results": results_for(T)},
            {"name": "b", "results": results_for(T, fail={4})},
        ],
        T,
        crit(),
    ),
    assess_case(
        "incomplete model",
        [{"name": "a", "results": results_for(T), "complete": False}],
        T,
        crit(max_rollout_p95_ms=500.0),
    ),
    assess_case(
        "source unusable", [{"name": "a", "results": results_for(T)}], T, crit(), usable=False
    ),
    assess_case(
        "too few groups",
        [{"name": "a", "results": results_for(T)}],
        T,
        crit(min_independent_groups=6),
    ),
    assess_case(
        "group confidence",
        [{"name": "a", "results": results_for(T, fail={0})}],
        T,
        crit(min_group_confidence="0.5"),
    ),
    assess_case(
        "group confidence high",
        [{"name": "a", "results": results_for(T)}],
        T,
        crit(min_group_confidence="0.95"),
    ),
    assess_case(
        "critical tasks pass",
        [{"name": "a", "results": results_for(T, fail={1})}],
        T,
        crit(critical_tasks=[T[0]["id"], T[2]["id"]], min_pass_rate="0.5"),
    ),
    assess_case(
        "critical task fails",
        [{"name": "a", "results": results_for(T, fail={2})}],
        T,
        crit(critical_tasks=[T[2]["id"], T[0]["id"]], min_pass_rate="0.5"),
    ),
    assess_case(
        "tool slices",
        [{"name": "a", "results": results_for(T, fail={0, 3})}],
        T,
        crit(
            min_pass_rate="0.5",
            tool_slices=[
                {"tool": "search", "min_pass_rate": "0.9"},
                {"tool": "email", "min_pass_rate": "0.5"},
            ],
        ),
    ),
    assess_case(
        "latency",
        [
            {"name": "a", "results": results_for(T), "p95": 450.0},
            {"name": "b", "results": results_for(T), "p95": 900.5},
        ],
        T,
        crit(max_rollout_p95_ms=500.0),
    ),
    assess_case(
        "latency unknown",
        [{"name": "a", "results": results_for(T), "p95": None}],
        T,
        crit(max_rollout_p95_ms=500.0),
    ),
    assess_case(
        "cost",
        [{"name": "a", "results": results_for(T)}, {"name": "b", "results": results_for(T)}],
        T,
        crit(
            max_cost_per_pass_usd="0.05",
            cost_plan={
                "run_id": "00000000-0000-0000-0000-000000000009",
                "revision": 1,
                "digest": "c" * 64,
            },
        ),
        costs={"a": "0.04", "b": "0.050001"},
    ),
    assess_case(
        "cost unknown",
        [{"name": "a", "results": results_for(T)}],
        T,
        crit(
            max_cost_per_pass_usd="0.05",
            cost_plan={
                "run_id": "00000000-0000-0000-0000-000000000009",
                "revision": 1,
                "digest": "c" * 64,
            },
        ),
        costs={"a": None},
    ),
    assess_case(
        "thirds",
        [{"name": "a", "results": results_for(tasks_for(3, 3))}],
        tasks_for(3, 3),
        crit(min_pass_rate="0.666667", min_independent_groups=1),
    ),
    assess_case(
        "two thirds",
        [{"name": "a", "results": results_for(tasks_for(3, 3), fail={0})}],
        tasks_for(3, 3),
        crit(min_pass_rate="0.666667", min_independent_groups=1),
    ),
    assess_case(
        "seven eighths",
        [{"name": "a", "results": results_for(tasks_for(7, 7), fail={0})}],
        tasks_for(7, 7),
        crit(min_pass_rate="0.857142", min_independent_groups=1),
    ),
]
out["assess"] = assessments


# --- checkpoint comparison and gates --------------------------------------
def scores(**kw):
    base = dict(
        passed=8,
        total=10,
        errors=0,
        p50_ms=100.0,
        p95_ms=200.0,
        estimated_usd_per_correct="0.012",
        estimated_usd_per_correct_with_startup="0.0150",
        serving_charge=None,
        recorded_usd_per_correct=None,
    )
    base.update(kw)
    return base


def try_scores(kw):
    try:
        s = cc.Scores(**kw)
        return s, True
    except ValueError:
        return None, False


scores_cases = []
for name, kw in [
    ("plain", scores()),
    ("no latency", scores(p50_ms=None, p95_ms=None)),
    ("inverted latency", scores(p50_ms=300.0, p95_ms=200.0)),
    ("negative latency", scores(p50_ms=-1.0)),
    ("huge latency", scores(p95_ms=1e13)),
    ("zero total", scores(total=0)),
    ("too many", scores(total=1001)),
    ("overflow", scores(passed=8, errors=3)),
    ("cost without passes", scores(passed=0)),
    (
        "no cost no passes",
        scores(
            passed=0, estimated_usd_per_correct=None, estimated_usd_per_correct_with_startup=None
        ),
    ),
    ("startup below", scores(estimated_usd_per_correct_with_startup="0.001")),
    ("startup without cost", scores(estimated_usd_per_correct=None)),
    ("bad cost text", scores(estimated_usd_per_correct="1e-3")),
    ("twelve places", scores(estimated_usd_per_correct="0.123456789012")),
    (
        "eleven places",
        scores(
            estimated_usd_per_correct="0.12345678901", estimated_usd_per_correct_with_startup="0.2"
        ),
    ),
    ("negative cost", scores(estimated_usd_per_correct="-0.1")),
]:
    _, valid = try_scores(kw)
    scores_cases.append({"name": name, "scores": kw, "valid": valid})
out["scores"] = scores_cases


def obs(**kw):
    base = dict(
        run_id="a" * 32,
        evaluation_run_id="a" * 32,
        model_sha256="1" * 64,
        has_recheck=False,
        gate_passed=True,
        test_sha256="2" * 64,
        grader_sha256="3" * 64,
        metric="exact_match",
        latency_unit="case",
        settings_sha256="4" * 64,
        settings=None,
        raw_order_minimum=None,
        receipt_verified=True,
        scores=cc.Scores(**scores()),
        customer_compute=None,
    )
    base.update(kw)
    return cc.Observation.model_construct(**base)


def comparison(name, a, b):
    reasons = list(cc._reasons(a, b))
    diff = None if reasons else cc._difference(a.scores, b.scores).model_dump()
    return {
        "name": name,
        "baseline": observation_json(a),
        "candidate": observation_json(b),
        "reasons": reasons,
        "difference": diff,
    }


def observation_json(o):
    return {
        "run_id": o.run_id,
        "model_sha256": o.model_sha256,
        "gate_passed": o.gate_passed,
        "test_sha256": o.test_sha256,
        "grader_sha256": o.grader_sha256,
        "metric": o.metric,
        "latency_unit": o.latency_unit,
        "settings_sha256": o.settings_sha256,
        "receipt_verified": o.receipt_verified,
        "scores": o.scores.model_dump(exclude={"serving_charge"}) if o.scores else None,
    }


def S(**kw):
    return cc.Scores(**scores(**kw))


compares = [
    comparison("equal", obs(), obs(model_sha256="9" * 64)),
    comparison(
        "improved",
        obs(),
        obs(
            model_sha256="9" * 64,
            scores=S(
                passed=10,
                p50_ms=90.5,
                p95_ms=150.25,
                estimated_usd_per_correct="0.01",
                estimated_usd_per_correct_with_startup="0.02",
            ),
        ),
    ),
    comparison(
        "regressed",
        obs(),
        obs(
            model_sha256="9" * 64,
            scores=S(
                passed=3,
                p50_ms=500.0,
                p95_ms=700.0,
                estimated_usd_per_correct="0.5",
                estimated_usd_per_correct_with_startup="0.6",
            ),
        ),
    ),
    comparison(
        "unknown costs",
        obs(),
        obs(
            model_sha256="9" * 64,
            scores=S(
                estimated_usd_per_correct=None,
                estimated_usd_per_correct_with_startup=None,
                p50_ms=None,
                p95_ms=None,
            ),
        ),
    ),
    comparison("same weights", obs(), obs()),
    comparison("no scores", obs(scores=None), obs(model_sha256="9" * 64)),
    comparison("both unscored", obs(scores=None), obs(model_sha256="9" * 64, scores=None)),
    comparison("different counts", obs(), obs(model_sha256="9" * 64, scores=S(total=20))),
    comparison("missing test", obs(test_sha256=None), obs(model_sha256="9" * 64)),
    comparison("different tests", obs(), obs(model_sha256="9" * 64, test_sha256="8" * 64)),
    comparison("different settings", obs(), obs(model_sha256="9" * 64, settings_sha256="8" * 64)),
    comparison("different metric", obs(), obs(model_sha256="9" * 64, metric="contains")),
    comparison("different unit", obs(), obs(model_sha256="9" * 64, latency_unit="model_request")),
    comparison("missing grader", obs(grader_sha256=None), obs(model_sha256="9" * 64)),
    comparison("different graders", obs(), obs(model_sha256="9" * 64, grader_sha256="8" * 64)),
    comparison("unverified", obs(), obs(model_sha256="9" * 64, receipt_verified=False)),
    comparison("no verdict", obs(gate_passed=None), obs(model_sha256="9" * 64)),
    comparison(
        "many reasons",
        obs(test_sha256=None, grader_sha256=None, scores=None),
        obs(settings_sha256="8" * 64),
    ),
    comparison(
        "cost precision",
        obs(
            scores=S(
                estimated_usd_per_correct="0.10", estimated_usd_per_correct_with_startup="0.2000"
            )
        ),
        obs(
            model_sha256="9" * 64,
            scores=S(
                estimated_usd_per_correct="0.0500", estimated_usd_per_correct_with_startup="0.1"
            ),
        ),
    ),
    comparison(
        "cost zero",
        obs(
            scores=S(estimated_usd_per_correct="0.5", estimated_usd_per_correct_with_startup="0.5")
        ),
        obs(
            model_sha256="9" * 64,
            scores=S(estimated_usd_per_correct="0.5", estimated_usd_per_correct_with_startup="0.5"),
        ),
    ),
    comparison(
        "thirds",
        obs(scores=S(passed=1, total=3, p50_ms=0.1, p95_ms=0.3)),
        obs(model_sha256="9" * 64, scores=S(passed=2, total=3, p50_ms=0.2, p95_ms=0.30000001)),
    ),
]
out["compare"] = compares


def report_of(**kw):
    base = {
        "gate_passed": True,
        "dataset_sha256": "a" * 64,
        "metric": "exact_match",
        "total": 10,
        "score": 0.9,
    }
    base.update(kw)
    return base


gates = []
for name, report, baseline in [
    ("pass no baseline", report_of(), None),
    ("failed gate", report_of(gate_passed=False, score=0.5), None),
    ("better", report_of(score=0.95), report_of(score=0.9)),
    ("equal", report_of(), report_of()),
    ("regressed", report_of(score=0.8), report_of(score=0.9)),
    ("regressed and failed", report_of(gate_passed=False, score=0.5), report_of(score=0.9)),
    ("other dataset", report_of(), report_of(dataset_sha256="b" * 64)),
    ("other metric", report_of(), report_of(metric="contains")),
    ("other count", report_of(), report_of(total=11)),
]:
    try:
        want = {"reasons": release_gates.comparison_gate(report, baseline)}
    except Conflict as exc:
        want = {"error": str(exc.args[0]) if exc.args else str(exc)}
    gates.append({"name": name, "report": report, "baseline": baseline, "want": want})
out["gate"] = gates

Path(__file__).with_name("python_cases.json").write_text(
    json.dumps(out, sort_keys=True, separators=(",", ":")) + "\n"
)
print({k: len(v) for k, v in out.items()})
