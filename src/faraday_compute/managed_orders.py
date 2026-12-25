"""Additional release checks for managed evaluations with explicit shipment worksheets."""

from dataclasses import dataclass

from .evaluator import load_cases
from .inference_models import InferenceError
from .local_lora.orders import HEADER
from .order_import import parse_import
from .order_practice import order_decision, release_label
from .store import Conflict


@dataclass(frozen=True)
class ShipmentReview:
    """Request-local serving policy derived from an accepted evaluation receipt."""

    orders_only: bool
    import_worksheet: bool = False

    def expected(self, request):
        messages = request.messages
        if self.import_worksheet:
            if len(messages) == 1 and messages[0].role == "user" and not request.tools:
                order = parse_import(messages[0].content)
                if order is not None:
                    return release_label(order)
            raise InferenceError(
                422,
                "Provide one order with order quantity, stock, reserved units and QA grade.",
                code="order_input",
            )
        if not self.orders_only and not any(
            HEADER.rstrip() in (message.content or "") for message in messages
        ):
            return None
        if len(messages) == 1 and messages[0].role == "user" and not request.tools:
            decision = order_decision(messages[0].content)
            if decision is not None:
                return decision
        raise InferenceError(
            422,
            "Send a single complete order with the reviewed release instruction.",
            code="order_input",
        )


def withhold_order(expected, response):
    """Never substitute a rule's label for a model prediction."""
    return expected is not None and (
        response.finish_reason != "stop"
        or bool(response.tool_calls)
        or not isinstance(response.text, str)
        or response.text.strip() != expected
    )


def order_review_error(identifier):
    return InferenceError(
        409,
        "Order decision withheld. Review the order before release. No retry was made.",
        identifier,
        code="order_review",
    )


@dataclass
class ShipmentCheck:
    digest: str
    total: int
    decisions: dict[str, str]
    minimum: float | None
    false_release: int = 0
    missed_ship: int = 0
    invalid: int = 0
    checked: int = 0

    def require_policy(self):
        if self.minimum is None:
            raise Conflict("Set an approved raw order minimum score in the workspace before launch")

    def observe(self, case, answer):
        # This callback never sees a failed request. The ordinary error gate covers those.
        expected = self.decisions.get(case["id"])
        if expected is None:
            return
        self.checked += 1
        actual = answer.strip()
        if actual not in {"ship", "hold"}:
            self.invalid += 1
        elif actual != expected:
            if actual == "ship":
                self.false_release += 1
            else:
                self.missed_ship += 1

    def record(self, report):
        report["raw_orders"] = {
            "total": len(self.decisions),
            "checked": self.checked,
            "false_release": self.false_release,
            "missed_ship": self.missed_ship,
            "invalid": self.invalid,
            "min_score": self.minimum,
        }
        report["gate_passed"] = self.passes(report)

    def passes(self, report):
        """Check fresh and recovered receipts before registering or restarting an endpoint."""
        orders = report.get("raw_orders")
        if not isinstance(orders, dict) or self.minimum is None:
            return False
        passed = report.get("passed")
        count = len(self.decisions)
        missed = orders.get("missed_ship")
        return (
            type(passed) is int
            and 0 <= passed <= self.total
            and 0 < count <= self.total
            and report.get("gate_passed") is True
            and report.get("dataset_sha256") == self.digest
            and type(report.get("total")) is int
            and report.get("total") == self.total
            and report.get("metric") == "exact_match"
            and type(report.get("errors")) is int
            and report.get("errors") == 0
            and passed / self.total >= self.minimum
            and all(
                type(orders.get(key)) is int
                for key in ("total", "checked", "invalid", "false_release", "missed_ship")
            )
            and 0 <= missed <= min(self.total - passed, count)
            and count - missed <= passed
            and (count - missed) / count >= self.minimum
            and orders["checked"] == orders["total"] == count
            and orders["invalid"] == orders["false_release"] == 0
        )


def shipment_check(runs, source, request, *, expand=False, held_out=None):
    """Check the whole pinned test file, including safety cases beyond a requested prefix."""
    if request["recipe"]["method"] in ("sft_env", "grpo_env", "reward"):
        return None
    path, digest = held_out or runs.files.held_out({"source": source, "request": request})
    cases = load_cases(path, digest, 10000, "exact_match")
    decisions = {}
    for case in cases:
        expected = order_decision(case["input"])
        if expected is None:
            # The synthetic narrative exercise also uses HEADER, without a worksheet.
            if case["input"].lstrip().startswith(HEADER.rstrip()) and "|" in case["input"]:
                raise Conflict("A raw order worksheet is incomplete or ambiguous")
            continue
        if expected != case["expected"].strip():
            raise Conflict("A raw order answer conflicts with its printed shipment rule")
        if case["id"] in decisions:
            raise Conflict("Use distinct raw order case IDs")
        decisions[case["id"]] = expected
    if not decisions:
        return None
    evaluation = request["evaluation"]
    if len(cases) > 1000:
        raise Conflict("Limit the raw order test split to 1,000 cases")
    if evaluation["metric"] != "exact_match" or (
        not expand and len(cases) > evaluation["max_samples"]
    ):
        raise Conflict("Use exact match and include the full test split for raw order decisions")
    policy = runs.profile.raw_order_min_score
    minimum = max(policy, evaluation["min_score"]) if policy is not None else None
    return ShipmentCheck(digest, len(cases), decisions, minimum)
