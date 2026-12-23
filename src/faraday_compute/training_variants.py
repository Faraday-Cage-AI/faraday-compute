"""Generate reviewable input variations from a fixed training partition."""

import re
from collections import Counter
from dataclasses import asdict
from typing import Literal

from pydantic import Field, StrictBool, model_validator

from .connectors import strict_json
from .customer_compute import verify_data_target
from .decision_boundaries import find_boundary, flat_record
from .learning_models import Actor, Contract, Digest
from .local_lora.orders import parse as parse_order
from .order_practice import matches_rule, order_decision
from .reviewed_uploads import CONTACT, CONTROL
from .source_data import encode, jsonl, normalize, sha
from .source_models import DatasetSpec
from .store import Conflict
from .trace_redaction import MARKER, redact

# Collision checks in cpu_revisions also need ambiguous numbers. Eligibility to
# rewrite an identifier is deliberately narrower than detection of a possible ID.
REFERENCE = re.compile(
    r"\b(?:order[ \t]+(?:#[ \t]*|(?:no\.?|id)[ \t]+)?|"
    r"(?:ticket|case|invoice|claim|po)[ \t]+(?:#[ \t]*|no\.?[ \t]+)?)"
    r"([0-9]{1,12})(?![\w/-]|[.,][0-9])",
    re.IGNORECASE,
)
FIELD = re.compile(r"[\w .-]{1,100}")


VariantRecipe = Literal["format-v1", "reference-v1", "boundary-v1", "reservation-v1"]
PreviewRecipe = Literal["auto", "gaps", VariantRecipe]


class VariantRequest(Contract):
    limit: int | None = Field(default=None, strict=True, ge=1, le=1000)
    recipe: PreviewRecipe


class VariantApproval(VariantRequest):
    # Save only a concrete recipe reviewed in the preview. Never reselect at write time.
    recipe: VariantRecipe
    selected: list[Digest] = Field(min_length=1, max_length=1000)
    approved_by: Actor
    approved_for_training: StrictBool

    @model_validator(mode="after")
    def reviewed(self):
        if not self.approved_for_training or len(set(self.selected)) != len(self.selected):
            raise ValueError("Approve a distinct selection of training variants")
        if redact(self.approved_by)[1]:
            raise ValueError("Remove credentials from the approval")
        return self


def alternate_format(prompt):
    """Retain every field value. Do not coerce JSON numbers or nested objects."""
    if prompt.startswith(("{", "[")):
        values = flat_record(prompt)
        if not values or not all(FIELD.fullmatch(k) for k in values):
            return None
        return "\n".join(f"{k} = {encode(v).decode()}" for k, v in reversed(values.items()))
    return encode({"request": prompt}).decode()


def alternate_reference(prompt, answer, digest):
    match = REFERENCE.search(prompt)
    if not match or REFERENCE.search(prompt, match.end()):
        return None
    if re.match(r"order[ \t]+[0-9]", match[0], re.IGNORECASE):
        return None  # A bare order number can be the quantity being requested.
    number = match.group(1)
    if number in answer or prompt.count(number) != 1:
        return None
    new_number = str(10000000 + int(digest[:12], 16) % 90000000)
    if new_number in prompt or new_number in answer:
        return None
    return prompt[: match.start(1)] + new_number + prompt[match.end(1) :]


def alternate_reservation(prompt, answer, withheld):
    """Cross the stock boundary by changing only Reserved under the explicit release rule."""
    if not matches_rule(prompt, answer):
        return None
    order = parse_order(prompt)
    if order.order in withheld or order.qa not in "AB" or order.stock < order.order:
        return None
    # With this much reserved, stock covers the order exactly. One more forces a hold.
    reserved = order.stock - order.order + int(answer == "ship")
    if reserved > order.stock:
        return None
    candidate = re.sub(r"(?i)(\breserved +)[0-9]+", lambda m: m[1] + str(reserved), prompt)
    decision = order_decision(candidate)
    if not decision or decision == answer:
        return None
    return candidate, decision


def _read(store, identifier, settings, profile, synthetic_only):
    parent = store.load("datasets", identifier)
    if (
        not parent.get("reviewed_upload")
        or parent.get("training_variants")
        or parent.get("training_review")
        or parent.get("trace_source")
        or len(parent["sources"]) != 1
        or "train.dpo.jsonl" in parent["files"]
    ):
        raise Conflict("Use an original reviewed upload of supervised examples")
    policy = parent["sources"][0]["policy"]
    if (
        policy["tenant"] != settings.tenant
        or policy["project"] != (profile.project if profile else "workspace")
        or set(policy["allowed_uses"]) != {"training", "evaluation"}
        or (synthetic_only and parent["evidence_kind"] != "synthetic")
    ):
        raise Conflict("The original upload is not approved for this workspace")
    if profile and (
        profile.compute.backend not in {"aws-sagemaker", "kubernetes"}
        or (profile.compute.backend == "aws-sagemaker" and not profile.compute.aws)
        or (profile.synthetic_only(settings) and parent["evidence_kind"] != "synthetic")
        or not any(m.kind == "causal-lm" and "sft" in m.methods for m in profile.models)
    ):
        raise Conflict("This workspace cannot train on the source dataset")
    if profile and parent["evidence_kind"] == "customer":
        if not profile.compute.customer_uploads_enabled(settings):
            raise Conflict("This workspace cannot accept company examples")
        verify_data_target(settings, profile)
    root = store._folder("datasets", identifier)
    files = {}
    for name, digest in parent["files"].items():
        content = (root / name).read_bytes()
        if sha(content) != digest:
            raise Conflict("Dataset changed during review")
        files[name] = content
    return parent, files


def _rows(data):
    return [strict_json(line) for line in data.decode().splitlines()]


def _input_key(prompt):
    record = flat_record(prompt)
    # A change from a quoted quantity to the same JSON integer is not a fresh case.
    if record:
        prompt = encode({k: str(v) for k, v in record.items()}).decode()
    return normalize(prompt)


def _choose(recipe, train, groups):
    """Use training evidence only. Never guess how changing a reference affects an answer."""
    if recipe not in {"auto", "boundary-v1"}:
        return recipe, None
    records = [flat_record(row["prompt"]) for row in train]
    labels = [row["completion"] for row in train]
    boundary = find_boundary(records, labels, [g["group"] for g in groups])
    if recipe == "boundary-v1":
        return recipe, boundary
    if boundary:
        existing = {_input_key(row["prompt"]) for row in train}
        for record, answer in zip(records, labels, strict=True):
            changed = boundary.cross(record, answer)
            if changed and _input_key(changed[0]) not in existing:
                return "boundary-v1", boundary
    elif all(matches_rule(r["prompt"], r["completion"]) for r in train):
        existing_orders = {parse_order(row["prompt"]) for row in train}
        for row in train:
            changed = alternate_reservation(row["prompt"], row["completion"], set())
            if changed and parse_order(changed[0]) not in existing_orders:
                return "reservation-v1", None
    return "format-v1", None


def training_partition(store, identifier, settings, profile, synthetic_only):
    """Check immutable files, split membership and overlap before deriving new rows."""
    parent, files = _read(store, identifier, settings, profile, synthetic_only)
    lineage = _rows(files["lineage.jsonl"])
    spec = DatasetSpec.model_validate(parent["spec"])
    by_split = {split: [] for split in ("train", "dev", "test")}
    for row in lineage:
        if store._split(row["group"], spec) != row["split"]:
            raise Conflict("Invalid saved partition")
        by_split[row["split"]].append(row)
    train = _rows(files["train.sft.jsonl"])
    seen = {_input_key(r["prompt"]) for r in train}
    if len(train) != len(by_split["train"]):
        raise Conflict("Invalid training partition")
    for split in ("dev", "test"):
        rows = _rows(files[f"{split}.eval.jsonl"])
        if len(rows) != len(by_split[split]) or any(
            record["id"] != source["id"]
            for record, source in zip(rows, by_split[split], strict=True)
        ):
            raise Conflict("Invalid evaluation partition")
        seen.update(_input_key(item["input"]) for item in rows)
    if len(seen) != len(lineage) or any(len(v) != parent["counts"][k] for k, v in by_split.items()):
        raise Conflict("Check the saved upload for overlap")
    return parent, files, by_split, train, seen


def focus_candidates(candidates, recipe, frequency, train, groups):
    """Keep boundary counterexamples or strengthen an observed minority.

    Only training labels affect selection. Reformatting cannot introduce a new
    class, prove an unseen rule, or fix a suspected bad singleton.
    """
    if recipe in {"reservation-v1", "boundary-v1"}:
        return candidates, "decision_boundary"
    if not 2 <= len(frequency) <= 12:
        return {}, "none"
    largest = max(frequency.values())
    eligible = {}
    for label, count in frequency.items():
        if len(label) > 64 or count * 4 > largest:
            continue
        support = {
            g["group"] for r, g in zip(train, groups, strict=True) if r["completion"] == label
        }
        if len(support) >= 2:
            eligible[label] = largest - count
    chosen = {}
    for key, entry in candidates.items():
        label = entry[0]["answer"]
        if eligible.get(label, 0):
            chosen[key] = entry
            eligible[label] -= 1
    return chosen, "rare_answer" if chosen else "none"


def generate(
    store, identifier, settings, profile, request: VariantRequest, *, synthetic_only=False
):
    """Preview without writes, or re-derive the exact variants the reviewer selected."""
    parent, files, by_split, train, seen = training_partition(
        store, identifier, settings, profile, synthetic_only
    )
    capacity = 1000 - len(seen)
    focused = request.recipe == "gaps"
    recipe, boundary = _choose("auto" if focused else request.recipe, train, by_split["train"])
    withheld = set()
    if recipe == "reservation-v1":
        for split in ("dev", "test"):
            for item in _rows(files[f"{split}.eval.jsonl"]):
                if order := parse_order(item["input"]):
                    withheld.add(order.order)
    frequency = Counter(r["completion"] for r in train)
    # Avoid reintroducing an existing decision under another field order.
    existing_orders = set()
    if recipe == "reservation-v1":
        existing_orders = {parse_order(row["prompt"]) for row in train}
    candidates = {}
    for seed, source in zip(train, by_split["train"], strict=True):
        prompt, answer = seed["prompt"], seed["completion"]
        if recipe == "boundary-v1":
            if not boundary:
                break
            changed = boundary.cross(flat_record(prompt), answer)
            if not changed:
                continue
            candidate, answer = changed
        elif recipe == "reservation-v1":
            changed = alternate_reservation(prompt, answer, withheld)
            if not changed:
                continue
            candidate, answer = changed
            order = parse_order(candidate)
            if order in existing_orders:
                continue
            existing_orders.add(order)
        elif recipe == "format-v1":
            candidate = alternate_format(prompt)
        else:
            candidate = alternate_reference(prompt, answer, source["source_sha256"])
        if (
            not candidate
            or len(candidate) > 4000
            or _input_key(candidate) in seen
            or CONTACT.search(candidate)
            or CONTROL.search(candidate)
            or MARKER in candidate
            or redact(candidate)[1]
        ):
            continue
        seen.add(_input_key(candidate))
        token = sha(encode([identifier, recipe, source["id"], candidate, answer]))
        candidates[token] = (
            {
                "id": token,
                "source_row": int(source["external_id"].removeprefix("row-")),
                "original": prompt,
                "original_answer": seed["completion"],
                "prompt": candidate,
                "answer": answer,
            },
            source,
        )
    candidates = dict(
        sorted(candidates.items(), key=lambda entry: frequency[entry[1][0]["answer"]])
    )
    if request.limit is not None:
        candidates = dict(list(candidates.items())[: min(capacity, request.limit)])
    rule = {"rule": asdict(boundary)} if boundary else {}
    if focused:
        # Filter the bounded, ordered page. Saving with the same concrete recipe
        # and limit can always reproduce all the selected IDs.
        candidates, focus = focus_candidates(
            candidates, recipe, frequency, train, by_split["train"]
        )
        rule["focus"] = focus if candidates else "none"
    if not isinstance(request, VariantApproval):
        return {
            **rule,
            "dataset": identifier,
            "evidence_kind": parent["evidence_kind"],
            "holdout_sha256": {
                split: parent["files"][f"{split}.eval.jsonl"] for split in ("dev", "test")
            },
            "recipe": recipe,
            "training_rows": len(train),
            "max_additions": capacity,
            "variants": [item for item, _ in candidates.values()],
        }
    chosen = set(request.selected)
    if len(chosen) > capacity:
        raise Conflict("Keep the dataset within 1,000 examples")
    if not chosen <= candidates.keys():
        raise Conflict("The selection changed. Preview these training examples again.")
    synthetic = []
    for token, (item, source) in candidates.items():
        if token not in chosen:
            continue
        train.append({"prompt": item["prompt"], "completion": item["answer"]})
        synthetic.append(
            {
                **source,
                "id": "case-" + token[:40],
                "parent_id": source["id"],
                "synthetic": True,
                "recipe": recipe,
            }
        )
    return save_augmented(
        store, parent, files, by_split, train, synthetic, recipe, request.approved_by, **rule
    )


def save_augmented(store, parent, files, by_split, train, synthetic, recipe, approved_by, **rule):
    """Write a new dataset version. Only training rows and lineage change."""
    if not synthetic or len(train) != len(by_split["train"]) + len(synthetic):
        raise Conflict("Check the reviewed training additions")
    files["train.sft.jsonl"] = jsonl(train)
    files["train.rl.jsonl"] = jsonl([{"prompt": r["prompt"]} for r in train])
    files["lineage.jsonl"] = jsonl(
        by_split["train"] + synthetic + by_split["dev"] + by_split["test"]
    )
    metadata = {k: v for k, v in parent.items() if k not in {"id", "files", "reviewed_upload"}}
    metadata["counts"] = {**parent["counts"], "train": len(train)}
    metadata["training_variants"] = {
        **rule,
        "source_dataset": parent["id"],
        "recipe": recipe,
        "added": len(synthetic),
        "approved_by": approved_by,
    }
    return store._write("datasets", metadata, files)
