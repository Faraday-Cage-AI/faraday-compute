"""Display affordable requests from one read transaction. Never authorizes dispatch."""

from decimal import Decimal
from functools import cached_property

from . import workspace_budget
from .db import DatabaseError
from .inference_budget import dollars, micro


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

    def describe(self, profile):
        budget = profile.get("budget")
        if not budget:
            return profile
        if self._limits is None:
            return {**profile, "funded_requests": 0, "funding_limit": "unavailable"}
        config = budget["config"]
        hold = micro(Decimal(config["reserve_per_request_usd"]))
        balance = micro(Decimal(budget["available_usd"]))
        scope = "shared"
        fields = {}
        workspace, projects = self._limits
        if workspace is not None:
            project = projects.get(config["project"], workspace)
            monthly = min(workspace, project)
            fields["monthly_available_usd"] = dollars(monthly)
            if monthly <= balance:
                scope = "project" if project < workspace else "workspace"
                balance = monthly
        affordable = balance // hold
        if profile["requests_remaining"] <= affordable:
            affordable = profile["requests_remaining"]
            scope = "endpoint"
        return {**profile, **fields, "funded_requests": affordable, "funding_limit": scope}
