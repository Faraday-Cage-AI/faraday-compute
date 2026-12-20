"""Exact dollar amounts and stable cursors for the read-only budget reports."""

from typing import Annotated, get_args

from pydantic import Field

from .learning_models import Contract

Amount = Annotated[str, Field(pattern=r"^(0|[1-9][0-9]{0,24})\.[0-9]{6}$")]
Cursor = Annotated[int, Field(ge=0, le=2**53 - 1)]


class Amounts(Contract):
    count: int = Field(strict=True, ge=0)
    held_usd: Amount


def check_totals(page, statuses):
    if (
        set(page.by_status) != set(get_args(statuses))
        or sum(v.count for v in page.by_status.values()) != page.total.count
        or sum(int(v.held_usd.replace(".", "")) for v in page.by_status.values())
        != int(page.total.held_usd.replace(".", ""))
        or any(
            (page.project and row.project != page.project)
            or (page.status and row.status != page.status)
            for row in page.items
        )
    ):
        raise ValueError("Inconsistent hold totals")
