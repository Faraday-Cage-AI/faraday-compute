"""Lossless input fields plus inventory arithmetic for reviewed order decisions."""

import re
from dataclasses import dataclass

from ..connectors import strict_json
from ..source_data import normalize
from ..store import Conflict
from .recipe import digest

# Accept only the known order worksheet or the exact legacy benchmark instruction.
# Dropping arbitrary policy text could change the task.
HEADER = (
    "Return ship only if QA is A or B and Stock minus Reserved covers the Order. "
    "Otherwise return hold. Label only.\n"
)
KEYS = {"order", "stock", "reserved", "qa"}


@dataclass(frozen=True)
class Order:
    order: int
    stock: int
    reserved: int
    qa: str

    def inventory_facts(self) -> str:
        """Expose arithmetic and the original grade, without a QA verdict or release label."""
        delta = self.stock - self.reserved - self.order
        sign = "minus" if delta < 0 else "plus" if delta > 0 else "zero"
        return (
            f"Order {self.order} | Reserved {self.reserved} | Stock {self.stock}\n"
            f"Balance {delta:+d} | Sign {sign}\nQA {self.qa}"
        )

    def format_v1(self) -> str:
        # QA and signed balance are independent features. No decision policy or labels.
        balance = self.stock - self.reserved - self.order
        return (
            f"Order {self.order} | Reserved {self.reserved} | Stock {self.stock}\n"
            f"QA {self.qa} | Balance {balance:+d}"
        )


def parse(text: str) -> Order | None:
    return _parse(text, matching=False)


def _parse(text: str, *, matching: bool) -> Order | None:
    if len(text) > 384 or not text.isascii():
        return None
    try:
        if text.startswith("{"):
            obj = strict_json(text)
            if not isinstance(obj, dict):
                return None
            pairs = list(obj.items())
        else:
            header = normalize(HEADER) + " " if matching else HEADER
            line = text.removeprefix(header)
            if not line.isprintable():
                return None
            pairs = [item.split() for item in line.split("|")]
        if len(pairs) != 4:
            return None
        fields = {k.lower(): v for k, v in pairs if k.isascii()}
        if fields.keys() != KEYS:
            return None
        qa = fields.pop("qa")
        if matching and isinstance(qa, str) and qa.isascii():
            qa = qa.upper()
        if not isinstance(qa, str) or not re.fullmatch("[A-Z]", qa):
            return None
        if not all(
            type(n) in (int, str) and re.fullmatch("[0-9]{1,9}", str(n)) for n in fields.values()
        ):
            return None
        return Order(qa=qa, **{k: int(v) for k, v in fields.items()})
    except (ValueError, RecursionError):
        return None


def require_order(text: str) -> Order:
    order = parse(text)
    if order is None:
        raise Conflict(
            "Use only Stock, Reserved and Order as nonnegative whole numbers up to "
            "9 digits, plus QA as one uppercase letter."
        )
    return order


def format_order(text: str, *, trained_grades: str | None = None) -> str:
    order = require_order(text)
    if trained_grades is not None and order.qa not in trained_grades:
        raise Conflict("This QA grade has no training examples. Review the order manually.")
    return order.format_v1()


def grade_key(dataset: str, text: str) -> str:
    return digest(f"{dataset}:qa:{require_order(text).qa}".encode())


def identity(text: str) -> str:
    # Derive the key *only* from normalized text. Case and whitespace edits
    # must never move an extra between the order and free-text hash domains,
    # even on replay when the original training text is no longer available.
    # Admission and formatting still require the exact schema and uppercase QA.
    normalized = normalize(text)
    order = _parse(normalized, matching=True)
    if order is not None:
        return digest(b"order-v1\0" + order.format_v1().encode())
    return digest(normalized.encode())
