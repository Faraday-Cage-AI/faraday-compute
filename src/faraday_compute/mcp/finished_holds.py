"""Read legacy Studio reservations without manufacturing billing evidence."""

import re
from uuid import UUID

from pydantic import TypeAdapter

from ..learning_models import Name
from ..ledger_pages import Amount
from ..managed_store import TERMINAL
from .operator import Problem

_AMOUNT = TypeAdapter(Amount)
_UNAVAILABLE = (
    "Cannot verify all finished holds on this Studio version. Check the current "
    "profile in training_catalog and individual runs in training_status."
)


def _units(value):
    return int(_AMOUNT.validate_python(value).replace(".", ""))


def _check(condition):
    if not condition:
        raise Problem(_UNAVAILABLE)


async def _snapshot(op, query):
    # Only budget administrators receive this field. Never substitute the less
    # restricted training catalog for a missing workspace budget.
    profile = (await op.request("workspace-budget")).get("compute_profile")
    _check(isinstance(profile, dict) and profile.get("name") == query.profile)
    project = TypeAdapter(Name).validate_python(profile["project"])
    _check(project and query.project in (None, project))
    catalog = await op.request("managed-runs/catalog")
    _check(catalog["profile"] == query.profile and catalog["project"] == project)
    holds = catalog["compute_holds"]
    finished = holds["finished"]
    total = _units(finished["total_usd"])
    _check(
        _units(holds["active_usd"]) == 0
        and 0 < total == _units(profile["held_usd"]) == _units(profile["finished_held_usd"])
        and total == _units(finished["training_usd"]) + _units(finished["serving_usd"])
    )
    items = finished["items"]
    _check(
        isinstance(items, list)
        and type(finished["run_count"]) is int
        and 0 < len(items) == finished["run_count"] <= min(10, query.limit)
    )
    runs = {}
    for item in items:
        key = item["run_id"]
        _check(re.fullmatch("[0-9a-f]{32}", key) and key not in runs)
        runs[key] = _units(item["held_usd"])
        _check(runs[key] > 0)
    _check(sum(runs.values()) == total)
    return project, runs, finished


async def _inspect(op, query):
    initial = await _snapshot(op, query)
    project, runs, finished = initial
    totals = {"training": 0, "serving": 0}
    stages = []
    for key, reserved in runs.items():
        run = await op.request(f"managed-runs/{UUID(key)}")
        _check(
            run["id"] == key
            and run["tenant"] == op.tenant
            and run["phase"] in TERMINAL
            and isinstance(run["compute"], list)
        )
        found = set()
        for entry in run["compute"]:
            stage = entry["stage"]
            _check(stage in totals and stage not in found)
            found.add(stage)
            held = _units(entry["held_usd"])
            if not held:
                continue
            _check(
                held == _units(entry["reserved_usd"])
                and entry["recorded_charge_usd"] is None
                and type(entry["revision"]) is int
                and entry["revision"] == 0
            )
            totals[stage] += held
            reserved -= held
            stages.append(dict(run_id=key, stage=stage, held_usd=entry["held_usd"]))
        _check(reserved == 0 and found)
    _check(len(stages) <= query.limit)
    _check(all(total == _units(finished[k + "_usd"]) for k, total in totals.items()))
    # Run revisions alone cannot detect a concurrent billing reconciliation.
    _check(await _snapshot(op, query) == initial)
    return {
        "source": "finished_run_snapshots",
        "profile": query.profile,
        "project": project,
        "finished_held_usd": finished["total_usd"],
        "finished_stages": stages,
        "billing_available": False,
        "notice": (
            "Current profile only. These reservations do not confirm cleanup or charges. "
            "Update Studio to check AWS billing eligibility."
        ),
        "studio_path": op.budget_path,
    }


async def inspect_finished(op, query):
    if not query.profile or query.after or query.status or not op.tenant:
        raise Problem(
            "This Studio version lacks stage receipts. Request the current profile by name "
            "without a cursor or status to review finished reservations."
        )
    try:
        return await _inspect(op, query)
    except (KeyError, ValueError, TypeError, AttributeError):
        raise Problem(_UNAVAILABLE) from None
