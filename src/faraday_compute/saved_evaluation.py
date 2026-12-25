"""Re-evaluate approved synthetic text exports on a newly priced AWS pool."""

from decimal import Decimal

from .managed_weights import registered_model
from .store import Conflict


def check_destination(journal, db, parent, profile, source_pin, *, matched=False):
    """Keep the same workspace, AWS principals, data boundary and catalog entry.

    This is an independent full-price check. Only matched comparisons can
    revisit a recovered capacity failure. First evaluations keep their
    separate, one-use funding contract.
    """
    original = journal.saved_profile(db, parent)
    before, after = original.compute.aws, profile.compute.aws
    if (
        source_pin != parent["profile_digest"]
        or parent["tenant"] != journal.tenant
        or profile.tenant != original.tenant
        or profile.name == original.name
        or profile.project != original.project
        or profile.compute.shared_root != original.compute.shared_root
        or original.customer_cloud
        or profile.customer_cloud
        or parent.get("customer_compute")
        or not before
        or not after
        or any(
            getattr(before, key) != getattr(after, key)
            for key in (
                "account_id",
                "region",
                "bucket",
                "prefix",
                "enable_thinking",
                "workload_role_arn",
                "execution_role_arn",
                "cleanup_role_arn",
            )
        )
        or not (parent["phase"] == "stopped" or (matched and parent["phase"] == "failed"))
        or parent["source"]["evidence_kind"] != "synthetic"
        or registered_model(parent) not in [m.model_dump(mode="json") for m in profile.models]
        or (
            parent["request"].get("instance_type")
            and parent["request"]["instance_type"] not in after.instance_types
        )
    ):
        raise Conflict("Use the original AWS profile to evaluate this checkpoint")
    from .matched_evaluation import held_out_digest

    return held_out_digest(parent)


def requires_review(parent, child):
    link = child["serving_from"]
    return "source_profile_sha256" in link or (
        parent["phase"] == "stopped"
        and link.get("evaluation_only") == "checkpoint"
        and "checkpoint_share" not in link
        and child["profile_digest"] != parent["profile_digest"]
    )


def verify_child(journal, db, parent, child):
    """Verify persisted evidence against the admitted destination, even after another rotation."""
    link, request = child["serving_from"], child["request"]
    if (
        parent["profile_digest"] == child["profile_digest"]
        or child["tenant"] != parent["tenant"]
        or link.get("run_id") != parent["id"]
        or link.get("parent_digest") != parent["digest"]
        or link.get("evaluation_only") != "checkpoint"
        or "checkpoint_share" in link
        or "capacity_retry" in link
        or "evaluation_funding" in child
        or request["serving_requests"]
        or Decimal(request["max_training_usd"]) != 0
        or request["recipe"] != parent["request"]["recipe"]
        or request.get("weights_from") != parent["request"].get("weights_from")
        or request.get("instance_type") != parent["request"].get("instance_type")
        or ("match_with" not in link and request["evaluation"] != parent["request"]["evaluation"])
        or request.get("reward_model") != parent["request"].get("reward_model")
        or parent.get("reward_binding") != child.get("reward_binding")
        or child["source"] != parent["source"]
        or child["model"] != parent["model"]
    ):
        raise Conflict("The private evaluation destination changed")
    profile = journal.saved_profile(db, child)
    test = check_destination(
        journal,
        db,
        parent,
        profile,
        link.get("source_profile_sha256"),
        matched="match_with" in link,
    )
    workflow = child.get("workflow") or {}
    if (
        workflow.get("test_file_sha256") != test
        or workflow.get("engine") != "text"
        or workflow.get("raw_order_check") is not False
    ):
        raise Conflict("The held-out test changed")
