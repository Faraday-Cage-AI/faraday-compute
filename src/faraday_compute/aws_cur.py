"""Private, offline CUR 2.0 reader for resource-filtered SageMaker exports.

The operator supplies the original manifest and every part from that delivery.
These files are evidence, never a substitute for verifying the source in AWS.
"""

import csv
import gzip
import io
import re
import zlib
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path

from .connectors import strict_json
from .managed_aws_billing import DAY, _period, _query, _stage_report, _window
from .managed_files import read_file
from .source_data import encode, sha
from .store import Conflict

COLUMNS = (
    "bill_invoice_id bill_bill_type bill_billing_period_start_date bill_billing_period_end_date "
    "line_item_usage_account_id line_item_line_item_type line_item_usage_start_date "
    "line_item_usage_end_date line_item_product_code line_item_usage_type line_item_operation "
    "line_item_resource_id line_item_usage_amount line_item_currency_code line_item_unblended_cost "
    "pricing_unit product_region_code identity_line_item_id"
).split()
LIMIT = 8 * 1024 * 1024
INVALID = "Check the complete final AWS export and matched resource usage. Keep the holds."


def _require(condition):
    if not condition:
        raise ValueError("Invalid private export")


def _amount(metric, unit):
    """CUR exports doubles, including scientific notation. Keep exact decimal digits."""
    text = metric["Amount"]
    _require(
        metric["Unit"] == unit
        and re.fullmatch(r"[0-9]{1,24}(?:\.[0-9]{1,36})?(?:[eE][+-]?[0-9]{1,3})?", text)
    )
    amount = Decimal(text)
    _require(Decimal("1e-30") <= amount < 100_000_000)
    return amount


def _stamp(value):
    # AWS CSV timestamps without an explicit offset are in UTC.
    _require(isinstance(value, str) and len(value) <= 40 and len(value) >= 19)
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    _require(stamp.utcoffset() == UTC.utcoffset(stamp))
    return stamp


@dataclass(frozen=True)
class Invoice:
    owner: str
    month: str
    rows: tuple[dict, ...]
    parts_digest: str

    def report(self, scopes, today):
        try:
            with localcontext() as ctx:
                ctx.prec = 80
                return self._report(scopes, today)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, ArithmeticError):
            raise Conflict(INVALID) from None

    def _report(self, scopes, today):
        start, end = _window(scopes)
        _query(scopes, batch=True)  # Distinct resource ARNs in one account and region.
        region, account = scopes[0].arn.split(":")[3:5]
        _require(account == self.owner)
        first = datetime.strptime(self.month, "%Y-%m").replace(tzinfo=UTC)
        following = (first + 32 * DAY).replace(day=1)
        _require(first.date() <= start < end <= following.date() <= today)
        selected = {s.arn: s for s in scopes}
        by_resource = {s.arn: {} for s in scopes}
        prefix = f"arn:aws:sagemaker:{region}:{account}:"
        for row in self.rows:
            arn = row["line_item_resource_id"]
            _require(
                row["line_item_usage_account_id"] == account
                and row["product_region_code"] == region
                and arn.startswith((prefix + "training-job/", prefix + "endpoint/"))
                and row["line_item_product_code"] == "AmazonSageMaker"
                and row["line_item_operation"] == "RunInstance"
                and row["line_item_line_item_type"] == "Usage"
                and row["line_item_currency_code"] == "USD"
                and row["pricing_unit"] in ("Hrs", "Hours")
                and row["bill_bill_type"] == "Anniversary"
                and re.fullmatch("[A-Za-z0-9-]{1,128}", row["bill_invoice_id"])
                and any(c in "123456789" for c in row["bill_invoice_id"])
                and _stamp(row["bill_billing_period_start_date"]) == first
                and _stamp(row["bill_billing_period_end_date"]) == following
            )
            begin = _stamp(row["line_item_usage_start_date"])
            finish = _stamp(row["line_item_usage_end_date"])
            _require(
                first <= begin < finish <= following
                and finish <= begin.replace(hour=0, minute=0, second=0, microsecond=0) + DAY
            )
            cost = {"Amount": row["line_item_unblended_cost"], "Unit": "USD"}
            usage = {"Amount": row["line_item_usage_amount"], "Unit": "Hrs"}
            _amount(cost, "USD")
            _amount(usage, "Hrs")
            # A resource-filtered delivery may include other completed or settled runs.
            if arn not in selected:
                continue
            day = begin.date()
            scope = selected[arn]
            _require(scope.start <= day < scope.end and day not in by_resource[arn])
            by_resource[arn][day] = dict(
                Keys=[arn, row["line_item_usage_type"]],
                Metrics=dict(UnblendedCost=cost, UsageQuantity=usage),
            )
        # Reuse the same exact SKU, training seconds, and serving window checks
        # as the resource-level Cost Explorer path, using final invoice rows.
        days = [{"Estimated": False} for _ in range((end - start).days)]
        items = [
            _stage_report(s, by_resource[s.arn], days, start, today, amount_reader=_amount)
            for s in scopes
        ]
        _require(all(i["status"] == "review" for i in items))
        return dict(
            status="review",
            source="aws-cur-2.0",
            period=_period(start, end),
            items=items,
            unblended_usage_usd=str(sum(Decimal(i["unblended_usage_usd"]) for i in items)),
            includes_credits=False,
            ledger_changed=False,
            response_sha256=self.parts_digest,
        )


def _load(raw, parts):
    m = strict_json(raw.decode("utf-8"))
    owner = re.fullmatch(
        r"arn:aws:bcm-data-exports:[a-z0-9-]+:([0-9]{12}):export/[A-Za-z0-9/_-]+", m["exportArn"]
    )
    _require(owner and re.fullmatch("[A-Za-z0-9_-]{1,128}", m["executionId"]))
    count = m["additionalInfo"]["rowCount"]
    _require(type(count) is int and 1 <= count <= 10000)
    columns = [item["name"] for item in m["columns"]]
    _require(len(set(columns)) == len(columns) and set(COLUMNS) <= set(columns))
    uris = m["dataFiles"]
    _require(isinstance(uris, list) and 1 <= len(uris) == len(parts) <= 32)
    names = {part.name: part for part in parts}
    _require(len(names) == len(uris))
    rows = []
    seen = set()
    digests = []
    remaining = compressed = LIMIT
    location = None
    for uri in uris:
        # No paths or URLs from the manifest are ever opened.
        folder, _, filename = uri.rpartition("/")
        match = re.fullmatch(
            r"s3://[a-z0-9.-]+/[A-Za-z0-9_./-]+/data/BILLING_PERIOD=(\d{4}-\d{2})"
            + r"(?:/[0-9][0-9TtZz:.+-]{6,44}-"
            + re.escape(m["executionId"])
            + r")?",
            folder,
        )
        _require(match and location in (None, folder) and filename.endswith(".csv.gz"))
        location = folder
        month = match[1]
        data = read_file(names.pop(filename), limit=compressed)
        compressed -= len(data)
        digests.append([filename, sha(data)])
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as zipped:
            content = zipped.read(remaining + 1)
        remaining -= len(content)
        _require(remaining >= 0)
        reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        _require(reader.fieldnames == columns)
        for row in reader:
            _require(None not in row and None not in row.values() and len(rows) < count)
            item = row["identity_line_item_id"]
            _require(item.strip() and item not in seen)
            seen.add(item)
            rows.append(row)
    _require(not names and len(rows) == count)
    return Invoice(owner[1], month, tuple(rows), sha(encode(digests)))


def delivery(manifest: Path, parts: list[Path]):
    try:
        raw = read_file(manifest)
        return raw, _load(raw, parts)
    except (
        OSError,
        EOFError,
        RuntimeError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        csv.Error,
        zlib.error,
    ):
        raise Conflict(INVALID) from None
