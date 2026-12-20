"""Generate reviewable cases by sampling inputs and computing labels from explicit rules."""

import json
from collections import Counter
from random import Random
from typing import Literal
from uuid import UUID

from pydantic import ConfigDict, Field, StrictBool, model_validator

from .connectors import strict_json
from .inference_models import ChatRequest, InferenceError
from .learning_models import Contract, Digest, Name
from .reviewed_uploads import CONTACT, CONTROL, Example
from .source_data import encode, normalize, sha
from .store import Conflict
from .synthetic_wording import WordingTest, add_wording_test
from .trace_redaction import KEY, MARKER, redact


def clean(value):
    if (
        not value.isprintable()
        or CONTACT.search(value)
        or CONTROL.search(value)
        or MARKER in value
        or redact(value)[1]
    ):
        raise ValueError("Use plain, non-sensitive field names and descriptions")


class Recipe(Contract):
    task: Literal["compare", "difference", "extract"]
    left: str = Field(min_length=1, max_length=40)
    right: str = Field(min_length=1, max_length=40)
    yes: str = Field(default="ship", min_length=1, max_length=40)
    no: str = Field(default="hold", min_length=1, max_length=40)

    @model_validator(mode="after")
    def check_rule(self):
        for value in (self.left, self.right, self.yes, self.no):
            clean(value)
            if not value[0].isalpha() or not all(c.isalnum() or c in " _-" for c in value):
                raise ValueError("Use simple field names and labels starting with a letter")
        if normalize(self.left) == normalize(self.right) or normalize(self.yes) == normalize(
            self.no
        ):
            raise ValueError("Use two different fields and two different labels")
        return self


class SyntheticExamples(Recipe):
    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "required": ["input_format"],
                        "properties": {"input_format": {"const": "json"}},
                    },
                    "then": {"properties": {"task": {"enum": ["compare", "difference"]}}},
                }
            ],
            "if": {"properties": {"task": {"const": "order_release"}}},
            "then": {
                "properties": {
                    "left": {"const": "Stock"},
                    "right": {"const": "Order"},
                    "yes": {"const": "ship"},
                    "no": {"const": "hold"},
                }
            },
            "else": {"required": ["left", "right"]},
        }
    )
    task: Literal["compare", "difference", "extract", "order_release"]
    input_format: Literal["worksheet", "json"] = Field(
        default="worksheet",
        description="Use json for a bare two-integer object on a dedicated endpoint.",
    )
    left: str = Field(
        default_factory=lambda: "Stock",
        min_length=1,
        max_length=40,
        description="Required for compare, difference and extract. Order release uses Stock.",
    )
    right: str = Field(
        default_factory=lambda: "Order",
        min_length=1,
        max_length=40,
        description="Required for compare, difference and extract. Order release uses Order.",
    )
    count: int = Field(default=60, strict=True, ge=1, le=1000)
    offset: int = Field(default=0, strict=True, ge=0, le=9999)
    seed: int = Field(default=42, strict=True, ge=0, le=2147483647)
    edge_percent: int = Field(default=25, strict=True, ge=0, le=100)
    pairs: StrictBool = False
    wording_test: WordingTest | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Extra comparison tests. Use a multiple of 24, up to 1,000 total rows.",
    )

    @model_validator(mode="after")
    def check_wording(self):
        if not self.wording_test:
            return self
        if self.task != "compare" or self.input_format != "worksheet" or self.offset:
            raise ValueError("Use a single worksheet comparison for a wording test")
        if self.count + self.wording_test.count > 1000:
            raise ValueError("At most 1,000 rows including the wording test")
        if self.wording_test.style == "stock_request" and (
            self.left,
            self.right,
            self.yes,
            self.no,
        ) != ("Stock", "Demand", "yes", "no"):
            raise ValueError("Stock requests require Stock, Demand, yes and no")
        return self

    @model_validator(mode="after")
    def check_page(self):
        if self.input_format == "json" and self.task not in ("compare", "difference"):
            raise ValueError("JSON inputs support comparisons and differences only")
        if self.input_format == "json" and any(
            KEY.search(name) for name in (self.left, self.right, self.yes, self.no)
        ):
            raise ValueError("Use public names for JSON inputs")
        if self.task == "order_release":
            if (self.left, self.right, self.yes, self.no) != ("Stock", "Order", "ship", "hold"):
                raise ValueError("Order release uses Stock, Order and the labels ship and hold")
        elif not {"left", "right"} <= self.model_fields_set:
            raise ValueError("Provide both numeric fields")
        if (not self.offset and self.count < 3) or self.offset + self.count > 10000:
            raise ValueError("Start with at least 3 examples and keep offset + count within 10,000")
        return self


def instruction(spec: Recipe) -> str:
    """The worksheet heading is part of the task. Never infer a rule from operands alone."""
    a, b = spec.left, spec.right
    if spec.task == "compare":
        return f"Return {spec.yes} when {a} is at least {b}, otherwise {spec.no}. Label only."
    if spec.task == "difference":
        return f"Subtract {b} from {a}. Return only the signed integer, without a leading plus."
    return f"Extract {a} and {b} as integers. Return only JSON with these exact keys."


SEPARATORS = [(" = ", ", "), (": ", "\n"), (" ", " | ")]


def _example(spec, x, y, i, style):
    a, b = spec.left, spec.right
    # Change order and format independently of the answer.
    fields = [(a, x), (b, y)]
    if style % 2:
        fields.reverse()
    if spec.input_format == "json":
        prompt = json.dumps(dict(fields), ensure_ascii=False, separators=(",", ":"))
    else:
        sep, joiner = SEPARATORS[style // 2]
        prompt = instruction(spec) + "\n" + joiner.join(k + sep + str(v) for k, v in fields)
    if spec.task == "compare":
        answer, wrong = (spec.yes, spec.no) if x >= y else (spec.no, spec.yes)
    elif spec.task == "difference":
        answer, wrong = str(x - y), str(x - y + 1)
    else:
        answer = encode({a: x, b: y}).decode()
        wrong = encode({a: x + 1, b: y}).decode()
    return Example(
        row=i + 1,
        group=sha(encode([a, x, b, y])),
        prompt=prompt,
        answer=answer,
        rejected=wrong if spec.pairs else None,
    )


def _order_examples(spec, rng, anchors, edges_at):
    """Cover every QA grade per 48 orders. Vary position independently of the decision."""
    from .local_lora.orders import HEADER, identity

    rows = []
    blocked = []
    # Each group of four includes an eligible order, a shortage and two QA holds with
    # sufficient stock. Rotate both approved grades through each inventory outcome.
    for i, order in enumerate(anchors[: spec.offset + spec.count]):
        if i % 4 == 0:
            if i % 48 == 0:
                blocked = list("CDEFGHIJKLMNOPQRSTUVWXYZ")
                rng.shuffle(blocked)
            if i % 8 == 0:
                first = rng.choice("AB")
            else:
                first = "A" if first == "B" else "B"
            choices = [
                (first, True),
                ("A" if first == "B" else "B", False),
                (blocked.pop(), True),
                (blocked.pop(), True),
            ]
            rng.shuffle(choices)
            if i == 0 and choices[-1][0] == first:
                choices.reverse()  # Even the minimum three-row preview includes both labels.
        grade, enough = choices[i % 4]
        reserved = rng.randrange(5001)
        if edges_at(i + 1) != edges_at(i):
            delta = rng.choice((0, 1)) if enough else -1
        else:
            delta = rng.randint(2, min(order, 500)) * (1 if enough else -1)
        stock = reserved + order + delta
        fields = [f"Stock {stock}", f"Reserved {reserved}", f"Order {order}", f"QA {grade}"]
        rng.shuffle(fields)
        if i < spec.offset:
            continue
        prompt = HEADER + " | ".join(fields)
        ship = grade in ("A", "B") and stock - reserved >= order
        rows.append(
            Example(
                row=i + 1,
                group=identity(prompt),
                prompt=prompt,
                answer="ship" if ship else "hold",
                rejected=("hold" if ship else "ship") if spec.pairs else None,
            )
        )
    return rows


def _numeric_examples(spec, rng, anchors, edges_at):
    rows = []
    for i, y in enumerate(anchors[: spec.offset + spec.count]):
        # Randomize which answer comes first in each pair, independently of formatting.
        if i % 2 == 0:
            positive = rng.choice((True, False))
        else:
            positive = not positive
        if edges_at(i + 1) != edges_at(i):
            delta = rng.choice((0, 1)) if positive else -1
        else:
            delta = (1 if positive else -1) * rng.randint(2, min(y, 500))
        style = rng.randrange(6)
        if i >= spec.offset:
            rows.append(_example(spec, y + delta, y, i, style))
    return rows


def synthetic_examples(spec: SyntheticExamples):
    """No source data, model invocation, or persistent objects."""
    rng = Random(spec.seed)
    # A fixed permutation and count-independent random draws keep every prefix stable.
    # Paging never needs to send completed rows back or cache a customer's examples.
    anchors = list(range(100, 10100))
    rng.shuffle(anchors)
    stop = spec.offset + spec.count

    def edges_at(n):
        return (n * spec.edge_percent + 50) // 100

    edges = edges_at(stop) - edges_at(spec.offset)
    if spec.task == "order_release":
        rows = _order_examples(spec, rng, anchors, edges_at)
    else:
        rows = _numeric_examples(spec, rng, anchors, edges_at)
    if len({normalize(row.prompt) for row in rows}) != spec.count:
        raise Conflict("Repeated examples detected. Change the seed.")
    version = "numeric-json-v1" if spec.input_format == "json" else "numeric-v1"
    preview = {
        "recipe": spec.model_dump(),
        "version": "order-release-v1" if spec.task == "order_release" else version,
        "evidence_kind": "synthetic",
        "edge_cases": edges,
        "labels": dict(Counter(r.answer for r in rows))
        if spec.task in ("compare", "order_release")
        else None,
        "metric": "json_match" if spec.task == "extract" else "exact_match",
        "model_requests": 0,
    }
    if spec.wording_test:
        add_wording_test(spec, rows, preview)
    return {**preview, "count": len(rows), "rows": [r.model_dump(exclude_none=True) for r in rows]}


class DraftRecipe(Contract):
    brief: str = Field(min_length=5, max_length=600)
    model: Name
    request_id: UUID
    endpoint_digest: Digest
    budget_digest: Digest
    approve_one_request: StrictBool

    @model_validator(mode="after")
    def approved(self):
        clean(self.brief)
        if not self.approve_one_request:
            raise ValueError("Confirm one model request to draft a rule")
        return self


INSTRUCTION = (
    "Suggest a synthetic data recipe. Return only one JSON object like "
    '{"task":"compare","left":"Available","right":"Requested","yes":"ship","no":"hold"}. '
    "Choose compare (left >= right gives yes, otherwise no), difference (left minus right), "
    "or extract (both numeric fields as JSON). All field names and labels must begin with a "
    "letter, use letters, digits, spaces, underscores or hyphens, and be at most 40 characters. "
    "Do not include examples, private data or other keys. For unsupported tasks return {}."
)


def draft_recipe(service, spec: DraftRecipe):
    # Only the brief and fixed format instruction go to the selected endpoint.
    endpoint = service.endpoint(spec.model)
    budget = endpoint.get("budget")
    if (
        not endpoint["enabled"]
        or endpoint["digest"] != spec.endpoint_digest
        or not budget
        or budget["digest"] != spec.budget_digest
    ):
        raise Conflict("Choose an enabled endpoint and refresh the expected budget")
    identifier = str(spec.request_id)
    answer = service.complete(
        ChatRequest.model_validate(
            {
                "model": spec.model,
                "max_tokens": min(192, endpoint["config"]["limits"]["max_output_tokens"]),
                "messages": [{"role": "user", "content": INSTRUCTION + "\nTask: " + spec.brief}],
            }
        ),
        identifier,
    )
    try:
        choice = answer["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError
        recipe = Recipe.model_validate(strict_json(choice["message"]["content"]))
    except (KeyError, TypeError, IndexError, ValueError, RecursionError):
        raise InferenceError(
            422, "Model returned no usable rule. Check usage and edit manually.", identifier
        ) from None
    return {"recipe": recipe.model_dump(), "request_id": identifier, "model_requests": 1}
