"""Display affordable requests from one read transaction. Never authorizes dispatch."""

from decimal import Decimal
from functools import cached_property
from typing import Literal

from . import workspace_budget
from .db import DatabaseError
from .inference_budget import dollars, micro
from .store import Conflict

MonthlyBlock = Literal["workspace", "project", "unavailable"]


def monthly_message(block: MonthlyBlock) -> str:
    if block == "unavailable":
        return "Cannot verify monthly usage. Refresh Budgets before changing the route."
    return f"Monthly {block} budget cannot cover one request. Review Budgets."


class RouteFundingBlocked(Conflict):
    """Only these fixed reasons are safe to save in a failed rollout receipt."""

    def __init__(self, block: MonthlyBlock):
        super().__init__(monthly_message(block))


class FundingPreview:
    """For one endpoint, alias or inventory page in a single database snapshot."""

    def __init__(self, db):
        self.db = db

    @cached_property
    def _limits(self):
        try:
            return workspace_budget.current_limits(self.db)
        except (DatabaseError, ValueError, KeyError, TypeError, ArithmeticError):
            # Keep the rest of Studio usable for recovery. Never fall back to a
            # larger allowance when monthly accounting is incomplete.
            return None

    def _monthly(self, project):
        if self._limits is None:
            return "unavailable", 0
        workspace, projects = self._limits
        if project in projects and workspace is not None and projects[project] < workspace:
            return "project", projects[project]
        return "workspace", workspace

    def monthly_block(self, project, reserve_usd) -> MonthlyBlock | None:
        """Would the next hold fit? Dispatch still checks and reserves atomically."""
        scope, balance = self._monthly(project)
        if balance is not None and balance < micro(Decimal(reserve_usd)):
            return scope
        return None

    def require_monthly(self, project, reserve_usd):
        if block := self.monthly_block(project, reserve_usd):
            raise RouteFundingBlocked(block)

    def describe(self, profile):
        budget = profile.get("budget")
        if not budget:
            return profile
        config = budget["config"]
        limit, monthly = self._monthly(config["project"])
        if limit == "unavailable":
            return {**profile, "funded_requests": 0, "funding_limit": "unavailable"}
        hold = micro(Decimal(config["reserve_per_request_usd"]))
        balance = micro(Decimal(budget["available_usd"]))
        scope = "shared"
        fields = {}
        if monthly is not None:
            fields["monthly_available_usd"] = dollars(monthly)
            if monthly <= balance:
                scope = limit
                balance = monthly
        affordable = balance // hold
        if profile["requests_remaining"] <= affordable:
            affordable = profile["requests_remaining"]
            scope = "endpoint"
        return {**profile, **fields, "funded_requests": affordable, "funding_limit": scope}
