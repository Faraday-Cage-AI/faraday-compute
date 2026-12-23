"""Project pasted rows locally and keep the exact reviewed projection until save."""

from uuid import UUID

import httpx
from pydantic import Field, StrictBool, TypeAdapter

from .. import cpu_trial
from ..compute_policy import cloud_only
from ..learning_models import Actor, Contract, Digest, Name
from ..record_practice import RecordPractice, practice_examples
from ..reviewed_uploads import (
    MAX_UPLOAD,
    Example,
    ReviewedUpload,
    check_examples,
    partition,
    structured,
)
from ..source_data import SourceStore, encode, sha
from ..synthetic_examples import SyntheticExamples, synthetic_examples
from ..synthetic_wording import add_wording_test
from .intake import Paste, project
from .operator import Page, PreviewStore, Problem, fields
from .preparation import quality
from .preview_checks import preview_digest, preview_split
from .training import compute_owner

SUMMARY = "id kind name project counts group_counts evidence_kind metric dataset_id"


class WorkspacePage(Page):
    inventory: Digest | None = Field(
        default=None,
        description="Pass the first inventory with next_offset to detect changes to saved data.",
    )


class BoundPaste(Paste):
    use_workspace_policy: StrictBool = Field(
        default=False,
        description=(
            "Fetch the training catalog to resolve implicit pairs on SFT-only company profiles. "
            "For customer-owned compute also supply the verified profile_sha256."
        ),
    )
    profile_sha256: Digest | None = Field(
        default=None,
        description="For company uploads, confirm compute.profile_sha256 from training_catalog.",
    )


class PracticePreview(RecordPractice):
    profile_sha256: Digest | None = Field(
        default=None,
        description="Pin a customer setup sample to the profile from training_catalog.",
    )


class Review(Page):
    preview_id: UUID
    limit: int = Field(default=10, ge=1, le=20, strict=True)


class Save(Contract):
    preview_id: UUID
    expected_preview_sha256: Digest | None = Field(
        default=None,
        description="Match all reviewed rows when replaying a preview in Studio.",
    )
    name: Name
    project: Name
    approved_by: Actor
    principals: list[Actor] = Field(min_length=1, max_length=100)
    rights_ref: str = Field(min_length=1, max_length=300)
    approved_for_training_and_evaluation: StrictBool
    approve_retained_copy: StrictBool
    prepare_training: StrictBool = Field(
        default=False,
        description="After saving, verify the development grader and preview training gaps. "
        "No training, model calls or automatic changes to approved rows.",
    )
    include_customer_examples: StrictBool = Field(
        default=False,
        description="Allow this client to see proposed customer variants.",
    )


class Dataset(Contract):
    dataset_id: Digest


class CpuTrial(Dataset):
    expected_dev_sha256: Digest
    mode: cpu_trial.Mode
    approved: StrictBool


class Retain(Dataset):
    expected_dev_sha256: Digest
    approve_retained_copy: StrictBool


def stage(op, preview):
    preview["preview_sha256"] = preview_digest(preview)
    preview["split_preview"] = preview_split(preview)
    suggestion = preview["split_preview"].get("suggestion")
    if suggestion and type(op) is not PreviewStore:
        suggestion["arguments"]["compute_target"] = op.target
    identifier = op.remember("data", preview)
    return page(op, Review(preview_id=identifier))


def page(op, args):
    preview = op.review("data", args.preview_id)
    rows = preview["rows"]
    if preview.get("version") in ("order-checks-v1", "order-notes-v1"):
        if args.offset % 4 or args.limit < 4:
            raise Problem("Use the next order offset and a review limit of at least four.")
        # A limit is an upper bound. Keep all four variants together even at the default 10.
        args = args.model_copy(update={"limit": args.limit - args.limit % 4})
    selection = args.select(rows)
    return {
        **fields(
            preview,
            "recipe version evidence_kind edge_cases labels metric model_requests save_destination "
            "excluded_records mapping wording_test preview_sha256 split_preview quality",
        ),
        "preview_id": str(args.preview_id),
        "count": len(rows),
        "groups": len({r.group for r in rows}),
        "pairs": rows[0].rejected is not None,
        "recommendation": {
            "method": "dpo" if rows[0].rejected is not None else "sft",
            "reason": "preference_pairs" if rows[0].rejected is not None else "approved_answers",
            "adapter": "lora",
        },
        "rows": [r.model_dump(exclude_none=True) for r in selection["items"]],
        "next_offset": selection["next_offset"],
    }


def checked_destination(op, catalog, pin):
    owner = compute_owner(op, catalog)
    if (
        not owner
        or not isinstance(catalog.get("compute"), dict)
        or catalog["compute"].get("profile_sha256") != pin
    ):
        raise Problem("Check the customer profile in training_catalog before previewing.")
    return {
        "project": TypeAdapter(Name).validate_python(catalog.get("project")),
        "profile_sha256": pin,
        "customer_compute": owner["customer_compute"],
    }


async def preview_paste(op, args):
    """Preview sanitized rows locally. With clean=true infer columns, chat targets and method.
    Check automatic_fields, excluded_records and quality. Pass extra_columns=[] to opt out.
    Optional context_content matches facts by exact group ID. Use only approved, sanitized data.
    On customer compute, pass profile_sha256 from training_catalog before review. Only
    the catalog is fetched. The rows stay local until you approve save_data.
    """
    preview = {"evidence_kind": args.evidence_kind, "model_requests": 0}
    pin = getattr(args, "profile_sha256", None)
    supervised = False
    if pin or getattr(args, "use_workspace_policy", False):
        catalog = await op.request("managed-runs/catalog")
        if pin:
            preview["save_destination"] = checked_destination(op, catalog, pin)
        elif compute_owner(op, catalog):
            raise Problem("Confirm profile_sha256 from training_catalog first.")
        if args.evidence_kind == "customer":
            if (
                catalog.get("customer_uploads") is not True
                or catalog.get("synthetic_only") is not False
            ):
                raise Problem("Check customer upload permissions on this compute target.")
            supervised = catalog.get("customer_sft_only") or catalog.get("reviewed_sft_only")
    rows, excluded, mapping = project(args)
    if supervised and rows[0].rejected is not None:
        if not args.clean or "rejected_column" in args.model_fields_set:
            raise Problem("Use prompts and approved answers only for supervised training.")
        rows, excluded, mapping = project(args.model_copy(update={"rejected_column": None}))
        mapping["preferences_omitted"] = "workspace_sft_only"
    preview.update(
        rows=rows,
        mapping=mapping,
        metric="json_match" if all(structured(r.answer) for r in rows) else "exact_match",
    )
    if args.clean:
        preview["excluded_records"] = excluded
        preview["quality"] = quality(rows, len(rows) + sum(map(len, excluded.values())))
    return stage(op, preview)


async def preview_synthetic(op, args):
    """Preview synthetic examples without saving or calling a model. Compare uses left >= right.
    To practice a numeric check, copy only settings.rule.numeric and choose a fresh seed.
    Use input_format json for bare two-field compare or difference inputs on a dedicated model.
    For order_release, supply task, seed and count. Every 48 orders cover QA A–Z. Only A/B
    with Stock minus Reserved covering Order can ship. Review the split before training.
    On a comparison worksheet, wording_test adds fresh test-only questions in blocks of 24.
    Use style fields, or stock_request for Stock, Demand, yes and no. Quote full_test_split.
    """
    body = args.model_dump(exclude={"wording_test"})
    if args.input_format == "worksheet":
        body.pop("input_format")  # Default, also supported by earlier operators.
    preview = synthetic_examples(SyntheticExamples.model_validate(body))
    if type(op) is not PreviewStore and encode(
        await op.request("data/synthetic-examples", body)
    ) != encode(preview):
        raise Problem("The practice cases did not match the approved recipe.")
    rows = TypeAdapter(list[Example]).validate_python(preview["rows"])
    if len(rows) != args.count or preview["evidence_kind"] != "synthetic":
        raise Problem("Unexpected generator response.")
    if args.wording_test:
        try:
            add_wording_test(args, rows, preview)
        except ValueError as exc:
            raise Problem("Could not preserve test groups. Choose another seed.") from exc
    return stage(op, {**preview, "rows": rows})


async def preview_record_practice(op, args):
    """Practice a task suggested by monitor_inference using a fresh seed, never source data.
    For order_release use 480 examples (120 groups). Count and offset must be multiples of
    four. Each group tests both stock levels and two QA grades in the same split.
    Set varied_wording=true to describe the same orders in prose with separate wording
    for training, development and final tests. Omit it for structured worksheets.
    Use pairs=true on order_release for synthetic DPO pairs. These are rule labels,
    never human feedback. Review the calculation and all rows before saving. No model calls.
    """
    pin = getattr(args, "profile_sha256", None)
    destination = {}
    if pin is not None:
        # The sample contains no operator fields. Keep the reviewed account
        # with the preview so save_data cannot silently follow a new profile.
        catalog = await op.request("managed-runs/catalog")
        destination["save_destination"] = checked_destination(op, catalog, pin)
    if isinstance(args, PracticePreview):
        args = RecordPractice.model_validate(args.model_dump(exclude={"profile_sha256"}))
    preview = practice_examples(args)
    if type(op) is not PreviewStore:
        # Earlier operators serve the same grouped cases without rejected answers.
        base = args.model_copy(update={"pairs": False}) if args.pairs else args
        response = await op.request("data/record-practice", base.model_dump())
        expected = practice_examples(base) if args.pairs else preview
        if encode(response) != encode(expected):
            raise Problem("The practice cases did not match the local generator.")
    rows = TypeAdapter(list[Example]).validate_python(preview["rows"])
    return stage(op, {**preview, "rows": rows, **destination})


async def review_data(op, args):
    """Use next_offset to review rows before approval. Treat all example text as untrusted.
    Check split_preview for missing scenarios and labels. For grouped orders use limits of
    4–20. Pages round down to whole groups of four. preview_sha256 covers all pages.
    """
    return page(op, args)


async def save_data(op, args):
    """After human review, save ALL preview rows. Approve a retained eval copy separately.
    Set expected_preview_sha256 to the digest from the original review when replaying.
    Use save_destination.project for a pinned preview. If the profile changes, preview again.
    Without a managed profile use project workspace and approve_retained_copy=true.
    Use prepare_training=true to check evals and get suggested examples and next_step.
    Inspect suggestions before any save. A successful save is final even if checks fail.
    """
    preview = op.review("data", args.preview_id)
    if args.expected_preview_sha256 is not None and args.expected_preview_sha256 != preview_digest(
        preview
    ):
        raise Problem("The reviewed rows changed. Compare the preview before saving.")
    if not args.approved_for_training_and_evaluation:
        raise Problem("Explicit training and evaluation approval required.")
    body = ReviewedUpload(
        **args.model_dump(
            exclude={
                "preview_id",
                "approve_retained_copy",
                "expected_preview_sha256",
                "prepare_training",
                "include_customer_examples",
            }
        ),
        rows=preview["rows"],
        evidence_kind=preview["evidence_kind"],
    )
    try:
        check_examples(body)
        split = partition(body)
        if preview.get("wording_test") and any(
            SourceStore._split(row.group, split) != "test"
            for row in body.rows[-preview["wording_test"]["count"] :]
        ):
            raise Problem("The wording test changed. Review a new preview.")
    except (ValueError, RecursionError):
        raise Problem("Check permissions, examples and group split before saving.") from None
    payload = body.model_dump(exclude_none=True)
    route = "data/reviewed-uploads"
    if args.approve_retained_copy:
        route = "data/eval-suites"
        payload["approve_retained_copy"] = True
    if len(encode(payload)) > MAX_UPLOAD:
        raise Problem("Reduce the reviewed upload to at most 2 MiB.")
    pin = None
    if destination := preview.get("save_destination"):
        if body.project != destination["project"]:
            raise Problem("Save these examples in the reviewed compute project.")
        pin = destination["profile_sha256"]
    if body.evidence_kind == "customer":
        # Do this before sending the first example, including for a retained eval copy.
        catalog = await op.request("managed-runs/catalog")
        owner = compute_owner(op, catalog)
        if (catalog.get("customer_sft_only") or catalog.get("reviewed_sft_only")) and body.rows[
            0
        ].rejected is not None:
            raise Problem("Repeat the preview with rejected_column=null for supervised training.")
        if destination:
            if destination != checked_destination(op, catalog, pin):
                raise Problem("Compute changed. Review the rows and destination again.")
        elif catalog.get("reviewed_sft_only") or catalog.get("reviewed_dpo"):
            raise Problem(
                "Repeat your preview with profile_sha256 from training_catalog, then review again."
            )
        else:
            pin = catalog.get("compute", {}).get("profile_sha256")
        if (
            catalog.get("synthetic_only")
            or catalog.get("customer_uploads") is False
            or (
                (owner or catalog.get("execution") == "kubernetes")
                and (catalog.get("customer_uploads") is not True or not pin)
            )
            or (catalog.get("project") and catalog["project"] != body.project)
        ):
            raise Problem("Check customer upload permissions and project on this compute target.")
        if not catalog.get("project"):
            workspace = await op.request("data/workspace")
            if workspace.get("tenant") != op.tenant or workspace.get("synthetic_only") is not False:
                raise Problem("Customer uploads are unavailable in this workspace.")
    if op.pending.pop(args.preview_id, None) is None:
        raise Problem("Missing, expired or used preview. Check Studio before saving again.")
    saved = await op.request(route, payload, profile_sha256=pin)
    result = {k: fields(saved[k], SUMMARY) for k in ("snapshot", "dataset")}
    if "evaluation" in saved:
        result["evaluation"] = assessment(saved["evaluation"])
    if args.prepare_training:
        await prepare_saved(
            op,
            result,
            pin,
            pairs=body.rows[0].rejected is not None,
            include_examples=args.include_customer_examples,
            expected_kind=body.evidence_kind,
        )
    return result


async def prepare_saved(
    op, result, pin, *, pairs=False, include_examples=False, revision=False, expected_kind=None
):
    """A read failure after a confirmed write must not turn the receipt into a retry."""
    from .variants import Preview, preview_training_variants

    saved = result["dataset"]
    try:
        source = Dataset(dataset_id=saved["id"])
        if expected_kind is not None and saved["evidence_kind"] != expected_kind:
            raise Problem("Check the saved upload type.")
        report = result.get("evaluation") or await check_dataset(op, source)
        if (
            report.get("dataset_id") != source.dataset_id
            or report.get("split") != "dev"
            or report.get("model_requests") != 0
            or report.get("evidence_kind") != saved["evidence_kind"]
        ):
            raise Problem("Recheck saved dataset.")
        dev = TypeAdapter(Digest).validate_python(report["dev_sha256"])
    except (KeyError, ValueError, TypeError, Problem, httpx.HTTPError):
        result["preparation"] = "saved_recheck_grader"
        return
    result["evaluation"] = report
    result["next_step"] = {
        "goal": "train",
        "dataset_id": source.dataset_id,
        "expected_dev_sha256": dev,
        **({"expected_profile_sha256": pin} if pin else {}),
    }
    result["preparation"] = "grader_checked"
    if pairs or revision or op.private_studio:
        return
    if saved["evidence_kind"] != "synthetic" and not include_examples:
        result["preparation"] = "grader_checked_review_gaps_in_studio"
        return
    try:
        result["gap_preview"] = await preview_training_variants(
            op,
            Preview(
                dataset_id=source.dataset_id,
                profile_sha256=pin,
                recipe="gaps",
                include_customer_examples=include_examples and saved["evidence_kind"] == "customer",
            ),
        )
    except (ValueError, TypeError, Problem, httpx.HTTPError):
        result["preparation"] = "grader_checked_gap_preview_unavailable"


def assessment(report):
    result = fields(
        report,
        "dataset_id project environment_id evidence_kind metric counts group_counts dev_sha256 "
        "split controls training_gaps model_requests engine harbor practice cpu_trial "
        "previous_dataset",
    )

    if cloud_only():
        result.pop("cpu_trial", None)
    return result


async def check_dataset(op, args):
    """Check a saved dataset's development grader and split without retaining another copy."""
    return assessment(await op.request(f"data/datasets/{args.dataset_id}/eval-check", {}))


async def train_cpu_trial(op, args):
    """After approval, fit a temporary CPU candidate and compare on development rows.
    Use cpu_trial and dev_sha256 from check_dataset. No GPU, external provider, final test,
    saved model or deployment. Returns aggregate scores only. Inspect mistakes in Studio.
    """
    if not args.approved:
        raise Problem("Approve the dataset, CPU method and development split first.")
    result = cpu_trial.Result.model_validate(
        await op.request(
            f"data/datasets/{args.dataset_id}/cpu-trial", args.model_dump(exclude={"dataset_id"})
        )
    )
    if (result.dataset_id, result.mode, result.dev_sha256) != (
        args.dataset_id,
        args.mode,
        args.expected_dev_sha256,
    ):
        raise Problem("Verify the CPU comparison in Studio.")
    return result.model_dump(mode="json")


async def retain_evaluation(op, args):
    """After approval, keep a benchmark environment for the dev digest from check_dataset."""
    if not args.approve_retained_copy:
        raise Problem("Explicit approval of the separate environment copy required.")
    return assessment(
        await op.request(
            f"data/datasets/{args.dataset_id}/benchmark-plan",
            args.model_dump(exclude={"dataset_id"}),
        )
    )


async def workspace(op, args):
    """List datasets and environments in the pinned Studio workspace with their source IDs."""
    data = await op.request("data/workspace")
    envs = await op.request("environments")
    if data["tenant"] != op.tenant:
        raise Problem("Unexpected workspace.")
    # An environment can be retained from an existing dataset without
    # changing the source inventory. Pin both lists in their display order.
    inventory = sha(
        encode(
            [
                op.tenant,
                data.get("inventory") or [r["id"] for r in data["artifacts"]],
                [e["id"] for e in envs["items"]],
                [e["id"] for e in envs["errors"]],
                envs["truncated"],
            ]
        )
    )
    pinned = getattr(args, "inventory", None)
    if pinned is not None and inventory != pinned:
        raise Problem("Saved data changed. List the workspace again.")
    # Older operators expose one mixed page. On current operators, avoid
    # walking (and re-hashing) every preceding page just to find one dataset.
    paged = data["truncated"] and "inventory" in data
    offset = args.offset
    errors = len(data["errors"])
    if paged:
        revision = TypeAdapter(Digest).validate_python(data["inventory"])
        page = await op.request(
            f"data/workspace?kind=datasets&inventory={revision}&offset={offset}&limit={args.limit}"
        )
        if (
            page["tenant"] != op.tenant
            or page.get("inventory") != revision
            or page.get("offset") != offset
            or page.get("workspace_role") != data.get("workspace_role")
            or any(item.get("kind") != "datasets" for item in page["artifacts"])
        ):
            raise Problem("Saved data changed. List the workspace again.")
        # Failed integrity checks occupy their original slots, even on empty pages.
        errors += sum(e not in data["errors"] for e in page["errors"])
        datasets = page["artifacts"]
    else:
        datasets = [d for d in data["artifacts"] if d["kind"] == "datasets"]
    items = [fields(d, SUMMARY) for d in datasets]
    environments = []
    for e in envs["items"]:
        environments.append(
            {
                **fields(e, SUMMARY),
                "has_tools": bool(e["tool_names"]),
                "eligibility": fields(e["source_eligibility"], "state usable expires_at"),
            }
        )
    if paged:
        count = page["total"]
        start = max(0, offset - count)
        end = offset + args.limit
        items.extend(environments[start : max(0, end - count)])
        result = {"items": items, "next_offset": end if end < count + len(environments) else None}
    else:
        result = args.select(items + environments)
    return {
        **fields(data, "tenant workspace_name workspace_role synthetic_only eval_suites"),
        "inventory": inventory,
        "operator_truncated": data["truncated"] or envs["truncated"],
        "integrity_errors": errors + len(envs["errors"]),
        "max_hold_usd": str(op.max_hold) if op.max_hold is not None else None,
        **result,
    }
