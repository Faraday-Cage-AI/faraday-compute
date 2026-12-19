"""Resolve an exact saved draft and split only development groups. No test examples."""

import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from pydantic import TypeAdapter

from ..compute_policy import cloud_only
from ..connectors import strict_json
from ..source_data import encode, sha
from ..source_models import DatasetSpec
from ..store import Conflict
from .contracts import OrderCoverage, Plan, Profile, Request


@dataclass
class Inputs:
    plan: Plan
    profile: Profile
    training: Path
    training_sha256: str
    preference_sha256: str | None
    search: list[dict]
    confirmation: list[dict]
    order_coverage: OrderCoverage | None = None


def profiles(tenant):
    path = os.getenv("FARADAY_IMPROVEMENT_PROFILES")
    if not path:
        return []
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(1048577)
        if len(data) > 1048576:
            raise ValueError()
        items = TypeAdapter(list[Profile]).validate_python(strict_json(data.decode()))
        owners = {}
        for item in items:
            if item.aws:
                arn = item.aws.function_arn
                if owners.setdefault(arn, item.tenant) != item.tenant:
                    raise ValueError("AWS dispatcher assigned to multiple workspaces")
        restricted = cloud_only()
        return [
            item
            for item in items
            if item.tenant == tenant and (not restricted or item.aws is not None)
        ]
    except (ValueError, OSError, RecursionError):
        raise Conflict("Check the operator's local improvement profiles") from None


def split_groups(rows, lineage):
    groups, assignments = {}, {}
    for item in lineage:
        group, split = item["group"], item["split"]
        if assignments.setdefault(group, split) != split:
            raise Conflict("A group crosses partitions")
        if split == "dev":
            groups[item.get("task_id", item.get("id"))] = group
    if len(rows) != len(groups) or {row["id"] for row in rows} != set(groups):
        raise Conflict("Development lineage changed")
    ordered = sorted(set(groups.values()), key=lambda group: sha(encode(group)))
    if len(ordered) < 2:
        raise Conflict("Use at least two independent development groups")
    reserved = set(ordered[: max(1, len(ordered) // 3)])
    search, confirmation = [], []
    for row in rows:
        (confirmation if groups[row["id"]] in reserved else search).append(row)
    return search, confirmation


def _rows(folder, manifest, name):
    data = (folder / name).read_bytes()
    if sha(data) != manifest["files"][name]:
        raise Conflict("Source changed during preparation")
    return [strict_json(line) for line in data.decode().splitlines()]


def plan_digest(plan: Plan) -> str:
    # Preserve the original approval encoding, including omitted local AWS fields.
    exclude = {"run_id"} if plan.aws else {"run_id", "aws"}
    return sha(encode(["improvement-v1", plan.model_dump(mode="json", exclude=exclude)]))


def profile_digest(profile: Profile) -> str:
    return sha(
        encode(profile.model_dump(mode="json", exclude={"aws"} if not profile.aws else set()))
    )


def _check_required(profile, folder, manifest, training_file, rows, covered):
    from ..local_lora.orders import format_order, identity

    # Only the operator host checks overlap. Never ship the reserved test set
    # to a worker or expose which split matched in an error.
    keys = set()
    for item in profile.required_cases:
        if covered:
            format_order(item.input, trained_grades=covered)
        key = identity(item.input)
        if key in keys:
            raise Conflict("Remove duplicate required cases")
        keys.add(key)
    if (
        any(identity(row["input"]) in keys for row in rows)
        or any(identity(row["prompt"]) in keys for row in _rows(folder, manifest, training_file))
        or any(identity(row["input"]) in keys for row in _rows(folder, manifest, "test.eval.jsonl"))
    ):
        raise Conflict("Required cases must be separate from the dataset")


def _preferences(store, manifest, rows, lineage):
    # Dataset exports omit rejected answers. Recover only the exact reviewed dev pairs.
    wanted = {item["id"]: item for item in lineage if item["split"] == "dev"}
    cases = {}
    spec = DatasetSpec.model_validate(manifest["spec"])
    for sid in {item["snapshot_id"] for item in wanted.values()}:
        snapshot = store.load("snapshots", sid)
        folder = store._folder("snapshots", sid)
        for record in _rows(folder, snapshot, "records.jsonl"):
            key = "case-" + sha(encode([sid, record["external_id"]]))[:40]
            if key in wanted:
                case = store._case(spec, sid, record)
                if case["source_sha256"] != wanted[key]["source_sha256"]:
                    raise Conflict("Preference source changed")
                cases[key] = case
    for row in rows:
        case = cases[row["id"]]
        if case["expected"] != row["expected"] or case["input"] != row["input"]:
            raise Conflict("Preference pair does not match its source")
        row["rejected"] = case["rejected"]


def resolve(drafts, request: Request) -> Inputs:
    body = drafts.get(request.draft_id)
    if body["digest"] != request.draft_digest or not body["ready_for_setup"]:
        raise Conflict("Reopen a current draft with an eligible source and a model")
    spec, source = body["spec"], body["source"]
    method, kind, sid = spec["method"], source["kind"], source["id"]
    matches = [
        p
        for p in profiles(body["tenant"])
        if p.project == source["policies"][0]["project"]
        and p.model_choice == spec["model_choice"]
        and p.method == method
        and p.source_id in (None, sid)
    ]
    if len(matches) != 1:
        raise Conflict("Configure one matching local profile for this project, model and method")
    profile = matches[0]
    if profile.record_token_probability and source["evidence_kind"] != "synthetic":
        raise Conflict("Token sampling is available only on synthetic workflows")
    if profile.aws and (
        source["evidence_kind"] != "synthetic"
        or kind != "datasets"
        or request != profile.aws.preset
    ):
        raise Conflict("Use the exact synthetic draft and limits configured for this AWS job")
    if spec["max_steps"] > profile.step_limit or request.trials > profile.trial_limit:
        raise Conflict("Reduce steps or trials to fit the operator limits")
    if method == "grpo_env" and spec["max_steps"] < 2:
        raise Conflict("Workflow RL needs at least two steps")
    if source["evidence_kind"] == "synthetic" and profile.feedback_origin == "human":
        raise Conflict("Synthetic preferences cannot be labeled as human feedback")
    store = drafts.artifacts
    manifest = store.metadata(kind, sid)
    folder = store._folder(kind, sid)
    lineage = _rows(folder, manifest, "lineage.jsonl")
    workflow = method.endswith("_env")
    rows = _rows(folder, manifest, "dev.tasks.jsonl" if workflow else "dev.eval.jsonl")
    if workflow:
        metric = "replay"
    elif method == "reward":
        metric = "preference"
        _preferences(store, manifest, rows, lineage)
    elif kind == "environments":
        metric = _rows(folder, manifest, "dev.tasks.jsonl")[0]["metric"]
    else:
        metric = manifest["spec"]["metric"]
    covered = None
    if request.order_balance:
        from ..local_lora.orders import require_order

        if method != "sft" or kind != "datasets" or metric != "exact_match":
            raise Conflict("Order balance requires a supervised dataset with exact match scoring")
        # Different spellings (JSON, worksheet and instruction) can encode the same order.
        # Reject such duplicates before a paid start, including across development groups.
        grades = Counter()
        seen = set()
        for example in _rows(folder, manifest, source["file"]):
            order = require_order(example["prompt"])
            grades[order.qa] += 1
            seen.add(order.format_v1())
        covered = "".join(sorted(grades))
        for row in rows:
            order = require_order(row["input"])
            if order.qa not in grades:
                raise Conflict(
                    "Add reviewed training examples for each QA grade used in development."
                )
            seen.add(order.format_v1())
        if len(seen) != source["counts"]["train"] + len(rows):
            raise Conflict("Use distinct orders for training and development")
    search, confirmation = split_groups(rows, lineage)
    fields = dict(
        **request.model_dump(mode="json"),
        method=method,
        source_id=sid,
        base_model_sha256=profile.base_model_sha256,
        reward_model_sha256=profile.reward_model_sha256,
        profile_sha256=profile_digest(profile),
        evidence_kind=source["evidence_kind"],
        metric=metric,
        train_count=source["counts"]["train"],
        search_count=len(search),
        confirmation_count=len(confirmation),
        steps_per_trial=spec["max_steps"],
        timeout_seconds=profile.timeout_seconds,
        start=profile.start.model_dump(),
        max_rank=profile.max_rank,
        batch_size=profile.batch_size,
        num_generations=profile.num_generations if method.startswith("grpo") else None,
    )
    if profile.required_cases:
        if method != "sft" or kind != "datasets" or metric != "exact_match":
            raise Conflict("Required cases need a supervised dataset with exact match scoring")
        if any(case.evidence_kind != source["evidence_kind"] for case in profile.required_cases):
            raise Conflict("Use required cases with the same evidence kind as the dataset")
        _check_required(profile, folder, manifest, source["file"], rows, covered)
        fields["required_count"] = len(profile.required_cases)
    coverage = None
    if covered:
        fields["order_grades"] = covered
        # Describe only the existing split. Do not touch targets, required checks or final tests.
        represented = {require_order(row["input"]).qa for row in confirmation}
        coverage = OrderCoverage(
            single_example_grades="".join(g for g in covered if grades[g] == 1),
            missing_confirmation_grades="".join(g for g in covered if g not in represented),
        )
    if profile.aws:
        fields["aws"] = profile.aws.job.model_dump(mode="json")
    plan = Plan(run_id=sha(encode(["improvement-v1", fields])), **fields)
    return Inputs(
        plan,
        profile,
        folder / source["file"],
        source["sha256"],
        manifest["files"].get("train.dpo.jsonl"),
        search,
        confirmation,
        coverage,
    )
