"""Build a bounded, text-free case breakdown from one managed synthetic receipt."""

from decimal import Decimal, InvalidOperation
from math import ceil, isfinite


def evaluation_summary(report):
    """Only the owning run detail can include the derived batch timings."""
    if isinstance(report, dict) and "synthetic_batches" in report:
        return {key: value for key, value in report.items() if key != "synthetic_batches"}
    return report


def _positions(values, count, total):
    return (
        isinstance(values, list)
        and len(values) == count
        and all(type(i) is int and 1 <= i <= total for i in values)
        and len(set(values)) == count
    )


def case_results(report, serving):
    """Allocate each timed call once, including calls that returned no answers."""
    batches = report.get("synthetic_batches")
    if not isinstance(batches, list) or not batches:
        return None
    total, passed, errors = (report.get(k) for k in ("total", "passed", "errors"))
    width = report.get("batch_size", 1)
    if (
        not all(type(n) is int for n in (total, passed, errors, width))
        or not 1 <= total <= 1000
        or not 0 <= passed <= total
        or not 0 <= errors <= total - passed
        or not 1 <= width <= 32
        or len(batches) != ceil(total / width)
        or report.get("batches", len(batches)) != len(batches)
    ):
        return None
    missed = report.get("synthetic_test_rows", {"incorrect": [], "errors": []})
    if not isinstance(missed, dict) or set(missed) != {"incorrect", "errors"}:
        return None
    if not _positions(missed["incorrect"], total - passed - errors, total) or not _positions(
        missed["errors"], errors, total
    ):
        return None
    incorrect, broken = set(missed["incorrect"]), set(missed["errors"])
    if incorrect & broken:
        return None

    rate = None
    if serving.get("hourly_usd") is not None:
        try:
            price = Decimal(str(serving["hourly_usd"]))
            if price.is_finite() and 0 < price < 10**12:
                rate = price
        except InvalidOperation:
            pass
    by_row = {}
    for k, batch in enumerate(batches, 1):
        if not isinstance(batch, dict) or set(batch) != {"rows", "latency_ms"}:
            return None
        rows, ms = batch["rows"], batch["latency_ms"]
        if (
            not _positions(rows, min(width, total - len(by_row)), total)
            or any(n in by_row for n in rows)
            or type(ms) not in (int, float)
            or not 0 <= ms <= 86400000
            or not isfinite(ms)
        ):
            return None
        price = (
            format(rate * Decimal(str(ms)) / (3600000 * len(rows)), ".12f")
            if rate is not None
            else None
        )
        for n in rows:
            by_row[n] = {
                "row": n,
                "result": "error" if n in broken else "incorrect" if n in incorrect else "correct",
                "batch": k,
                "latency_ms": ms,
                "estimated_call_usd": price,
            }
    return [by_row[n] for n in range(1, total + 1)]
