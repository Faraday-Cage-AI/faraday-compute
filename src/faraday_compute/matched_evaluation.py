"""Shared limits for a private, two-checkpoint test (Roma FC-53)."""

from typing import Annotated

from pydantic import Field, model_validator

from .learning_models import Contract, Digest
from .managed_models import ManagedEvaluation
from .source_data import encode, sha
from .store import Conflict

RunID = Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]


class MatchPlan(Contract):
    models: dict[RunID, Digest] = Field(min_length=2, max_length=2)
    test_sha256: Digest
    settings: ManagedEvaluation

    @model_validator(mode="after")
    def distinct(self):
        if len(set(self.models.values())) != 2:
            raise ValueError("Choose checkpoints with different weights")
        return self

    def binding(self, peer, input_tokens=None):
        # Legacy attempts only bound the output limits. Keep their receipts readable.
        limits = {} if input_tokens is None else {"matched_input_tokens": input_tokens}
        digest = sha(encode({**self.model_dump(mode="json"), **limits}))
        return {"match_with": peer, "match_sha256": digest, **limits}


def shared_input_tokens(a, b):
    lengths = {p["request"]["recipe"]["max_length"] for p in (a, b)}
    return min(lengths) if len(lengths) > 1 else None


def held_out_digest(run):
    from .managed_serving import _ungraded_digest

    result = run["result"]
    workflow = run.get("workflow") or {}
    recorded = result.get("evaluation") or {}
    test = workflow.get("test_file_sha256") or recorded.get("dataset_sha256")
    if (
        not test
        or not (
            (
                run["phase"] == "stopped"
                and result.get("cleanup_complete")
                and recorded.get("gate_passed") is True
            )
            or _ungraded_digest(run) == test
        )
        or "serving_from" in run
        or result.get("artifact", {}).get("kind") != "causal-lm"
        or run["source"]["kind"] != "datasets"
        or run["request"]["recipe"].get("order_balance")
        or run["request"]["recipe"]["method"] in ("sft_env", "grpo_env")
        or workflow.get("raw_order_check")
        or "raw_orders" in recorded
        or (recorded and recorded.get("dataset_sha256") != test)
    ):
        raise Conflict("Choose two saved text checkpoints with a recorded test file")
    return test


def plan(runs, db, a, b):
    """Never change a release gate or select an easier subset after seeing results."""
    for run in (a, b):
        runs.artifact_access(run, db=db)
    test = held_out_digest(a)
    # artifact_access validated both sources against the current manifest.
    # SFT and DPO use different training files on the same dataset version.
    if a["id"] == b["id"] or a["source"]["id"] != b["source"]["id"] or held_out_digest(b) != test:
        raise Conflict("Choose different checkpoints from the same data version and test file")
    x, y = (ManagedEvaluation.model_validate(r["request"]["evaluation"]) for r in (a, b))
    count = a["source"]["counts"]["test"]
    if x.metric != y.metric or not count or count > min(x.max_samples, y.max_samples):
        raise Conflict("Both checkpoints must allow the same metric and the full test set")
    models = {r["id"]: r["result"]["artifact"]["model_sha256"] for r in (a, b)}
    if len(set(models.values())) != 2:
        raise Conflict("Choose checkpoints with different weights")
    return MatchPlan(
        models=models,
        test_sha256=test,
        settings=ManagedEvaluation(
            metric=x.metric,
            min_score=max(x.min_score, y.min_score),
            max_samples=count,
            max_tokens=min(x.max_tokens, y.max_tokens),
            request_timeout_seconds=min(x.request_timeout_seconds, y.request_timeout_seconds),
        ),
    )


def latest(runs, db, run, peer, spec):
    row = db.execute(
        """SELECT id FROM managed_runs WHERE tenant=? AND CASE WHEN json_valid(body)
           THEN json_extract(body,'$.serving_from.run_id')=?
           AND json_extract(body,'$.serving_from.match_with')=? END
           ORDER BY rowid DESC LIMIT 1""",
        (run["tenant"], run["id"], peer["id"]),
    ).fetchone()
    if not row:
        return None
    child = runs.journal.get(row["id"], db)
    if "source_profile_sha256" in child["serving_from"]:
        from .saved_evaluation import verify_child

        verify_child(runs.journal, db, run, child)
    verify(child, run, peer, spec)
    runs.artifact_access(child, db=db)
    return child


def verify(child, parent, peer, spec):
    link, request = child["serving_from"], child["request"]
    limit = shared_input_tokens(parent, peer) if "matched_input_tokens" in link else None
    if (
        link.get("run_id") != parent["id"]
        or link.get("evaluation_only") != "checkpoint"
        or "evaluation_funding" in child
        or child["tenant"] != parent["tenant"]
        or (
            child["profile_digest"] != parent["profile_digest"]
            and link.get("source_profile_sha256") != parent["profile_digest"]
        )
        or "capacity_retry" in link
        or "checkpoint_share" in link
        or link["parent_digest"] != parent["digest"]
        or ("matched_input_tokens" in link and limit is None)
        or any(link.get(k) != v for k, v in spec.binding(peer["id"], limit).items())
        or child["source"] != parent["source"]
        or child["model"] != parent["model"]
        or request["recipe"] != parent["request"]["recipe"]
        or request.get("weights_from") != parent["request"].get("weights_from")
        or request.get("instance_type") != parent["request"].get("instance_type")
        or request["serving_requests"]
        or request["evaluation"] != spec.settings.model_dump(mode="json")
        or child["workflow"]["test_file_sha256"] != spec.test_sha256
        or child["workflow"]["engine"] != "text"
        or child["workflow"]["raw_order_check"] is not False
        or (
            ("artifact" in child["result"] or "evaluation" in child["result"])
            and child["result"].get("artifact") != parent["result"]["artifact"]
        )
    ):
        raise Conflict("The private test no longer matches the reviewed pair")
