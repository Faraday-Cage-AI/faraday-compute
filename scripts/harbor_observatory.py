"""Generate a synthetic telescope scheduling environment for the Studio import API."""

import argparse
import json
import random
from pathlib import Path

from faraday_compute.environment_data import EnvironmentStore
from faraday_compute.environment_models import EnvironmentSpec
from faraday_compute.environment_runtime import ReplaySession
from faraday_compute.managed_harbor import check_allowance
from faraday_compute.managed_models import ManagedEvaluation
from faraday_compute.source_data import jsonl
from faraday_compute.workflow_policy import demonstrations, supervised_examples

FIELDS = 48
DEFAULT_SEED = 314159


def clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def tasks(seed):
    """Counterfactuals share a target, an observation duration and a split."""
    rng = random.Random(seed)
    refs = iter(rng.sample(range(10000, 100000), FIELDS * 3))
    rows = []
    for number in range(1, FIELDS + 1):
        group = f"field-{number:03d}"
        need = rng.randrange(12, 31)
        start = rng.randrange(65, 180)
        sites = rng.sample(["East", "West"], 2)
        first = {"site": sites[0], "start": clock(start), "minutes": need + rng.randrange(6)}
        second = {
            "site": sites[1],
            "start": clock(start + 40),
            "minutes": need + rng.randrange(6),
        }
        # The first two cases differ only in the reservation result. The third
        # loses the same slot, but the other window is one minute too short.
        for unavailable, short in ((False, False), (True, False), (True, True)):
            ref = f"obs-{next(refs)}"
            backup = dict(second, minutes=need - 1) if short else second
            calls = [
                {
                    "name": "windows",
                    "description": "List tonight's windows for this target, earliest first.",
                    "arguments": {},
                    "result": [first.copy(), backup.copy()],
                }
            ]
            answer = "defer"
            for slot in [first, backup]:
                if slot["minutes"] < need:
                    continue
                taken = unavailable and slot["site"] == first["site"]
                calls.append(
                    {
                        "name": "reserve",
                        "description": "Try to book one site. A window can be taken.",
                        "arguments": {"site": slot["site"]},
                        "result": {"status": "taken" if taken else "confirmed"},
                    }
                )
                if not taken:
                    answer = slot["site"]
                    break
            rows.append(
                {
                    "id": ref,
                    "group": group,
                    "input": (
                        f"{ref}: Observe {group} for {need} continuous minutes. "
                        "Read windows. Try sites that fit in time order until confirmed. "
                        "Return East or West if booked, otherwise defer."
                    ),
                    "calls": calls,
                    "expected": answer,
                    "metric": "exact_match",
                    "review_ref": "synthetic:observatory-rules-v1",
                    "approved": True,
                }
            )
    # Never encode the expected action in the request number or file order.
    rng.shuffle(rows)
    return rows


def build(tenant, project, seed=DEFAULT_SEED):
    spec = EnvironmentSpec(
        name="night-shift",
        evidence_kind="synthetic",
        source_ref=f"synthetic://faraday/observatory/v1/{seed}",
        policy={
            "tenant": tenant,
            "project": project,
            "principals": ["synthetic-fixture"],
            "approved_by": "synthetic-fixture",
            "rights_ref": "Generated telescope scheduling examples only",
            "allowed_uses": ["training", "evaluation"],
        },
    )
    content = jsonl(tasks(seed)).decode()
    # Fail before export if the import or the managed Harbor gate would reject it.
    _, files = EnvironmentStore.prepare_environment(spec, content)
    test = [json.loads(line) for line in files["test.tasks.jsonl"].splitlines()]
    check_allowance(test, ManagedEvaluation().model_dump())
    return {**spec.model_dump(mode="json"), "content": content}, files


def scenario(task):
    """Use Studio's grader to record each possible button at each valid prefix."""
    actions = {
        "windows": {"tool": "windows", "arguments": {}},
        **{site: {"tool": "reserve", "arguments": {"site": site}} for site in ("East", "West")},
        **{f"report-{site}": {"final": site} for site in ("East", "West", "defer")},
    }
    prefix = []
    turns = []
    for call in [*task["calls"], None]:
        choices = {}
        for key, action in actions.items():
            replay = ReplaySession(task)
            for step in prefix:
                replay.step(step)
            result = replay.step(action)
            choices[key] = result["status"]
        if call:
            prefix.append({"tool": call["name"], "arguments": call["arguments"]})
        turns.append(choices)
    return {
        "minutes": int(task["input"].split(" for ")[1].split()[0]),
        "responses": [call["result"] for call in task["calls"]],
        "turns": turns,
    }


def preview(files):
    """Keep the playable file separate from the training and final evaluation records."""
    cases = {}
    for line in files["dev.tasks.jsonl"].splitlines():
        task = json.loads(line)
        name = task["group"]
        label = "retry" if len(task["calls"]) == 3 else "direct"
        if task["expected"] == "defer":
            label = "defer"
        cases.setdefault(name, {})[label] = scenario(task)
    page = Path(__file__).with_name("observatory.html").read_text(encoding="utf-8")
    logo = Path(__file__).resolve().parents[1] / "packages/studio/static/faraday-logo.svg"
    data = json.dumps(cases, sort_keys=True, separators=(",", ":")).replace("<", r"\u003c")
    return page.replace("__LOGO__", logo.read_text(encoding="utf-8")).replace("__CASES__", data)


def check_actions(files, tokenizer):
    """Check the managed workflow's per-turn limits without loading a model."""
    config = {"max_length": 512, "max_completion_length": 48}
    if tokenizer.eos_token_id is None:
        raise ValueError("Workflow actions need a stop token")
    counts = {}
    longest_prompt = longest_action = 0
    for split in ("train", "dev", "test"):
        rows = [json.loads(line) for line in files[f"{split}.tasks.jsonl"].splitlines()]
        counts[split] = 0
        examples = supervised_examples(rows, tokenizer, config)
        for (_, expected), (prompt, target) in zip(demonstrations(rows), examples, strict=True):
            if tokenizer.decode(target, skip_special_tokens=True) != expected:
                raise ValueError("Tokenizer changed a recorded tool call or answer")
            longest_prompt = max(longest_prompt, len(prompt))
            longest_action = max(longest_action, len(target))
            counts[split] += 1
    return {
        "actions": counts,
        "max_prompt_tokens": longest_prompt,
        "max_action_tokens": longest_action,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tenant")
    parser.add_argument("--project")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--play", action="store_true", help="Print an offline HTML practice session")
    modes.add_argument(
        "--check-tokenizer", type=Path, help="Check actions with local tokenizer files"
    )
    args = parser.parse_args()
    if not (args.play or args.check_tokenizer) and not (args.tenant and args.project):
        parser.error("Set --tenant and --project to export a Studio environment")
    payload, files = build(args.tenant or "demo", args.project or "review", args.seed)
    if args.play:
        print(preview(files))
        return
    if args.check_tokenizer:
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(
            args.check_tokenizer, local_files_only=True, trust_remote_code=False
        )
        payload = check_actions(files, tokenizer)
    print(json.dumps(payload, separators=(",", ":")))


if __name__ == "__main__":
    main()
