"""Additional release checks for managed evaluations with explicit shipment worksheets."""

from dataclasses import dataclass

from .evaluator import load_cases
from .order_practice import order_decision
from .store import Conflict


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
        return (
            type(passed) is int
            and 0 <= passed <= self.total
            and report.get("gate_passed") is True
            and report.get("dataset_sha256") == self.digest
            and report.get("total") == self.total
            and report.get("metric") == "exact_match"
            and report.get("errors") == 0
            and passed / self.total >= self.minimum
            and type(orders.get("missed_ship")) is int
            and 0 <= orders["missed_ship"] <= self.total - passed
            and orders.get("checked") == orders.get("total") == len(self.decisions)
            and orders.get("invalid") == orders.get("false_release") == 0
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
            continue
        if expected != case["expected"].strip():
            raise Conflict("A raw order answer conflicts with its printed shipment rule")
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
