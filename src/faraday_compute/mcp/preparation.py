"""Conservative local projection. Never infer a business label from an unreviewed outcome."""

import re
from collections import Counter

from ..column_plan import role_key
from ..reviewed_uploads import CONTACT, CONTROL, MARKER
from ..source_data import normalize
from ..trace_redaction import redact
from .operator import Problem

# Same opt-out defaults as Studio's preparation.ts. No open text, IDs or historical outcomes.
QUANTITIES = {
    "stock",
    "onhand",
    "stockonhand",
    "available",
    "availableqty",
    "availablequantity",
    "reserved",
    "reservedqty",
    "reservedquantity",
    "demand",
    "requested",
    "requestedqty",
    "requestedquantity",
    "orderqty",
    "orderquantity",
    "itemqty",
    "quantity",
    "qty",
    "minimumstock",
    "reorderpoint",
    "capacity",
    "leadtime",
    "leadtimedays",
    "budget",
    "amount",
    "expense",
    "limit",
    "unitprice",
    "price",
    "threshold",
}
GRADES = {"qa", "qagrade", "qualitygrade"}
MEASURE = re.compile(r"-?(0|[1-9][0-9]{0,8})(\.[0-9]{1,6})?")
GRADE = re.compile(r"[A-Za-z]")
PRIMARY = (
    "requested",
    "requestedqty",
    "requestedquantity",
    "orderqty",
    "orderquantity",
    "itemqty",
    "quantity",
    "qty",
    "demand",
    "amount",
    "expense",
    "stock",
    "available",
)


def eligible(k):
    return bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9 ._-]{0,79}", k)) and (
        role_key(k) in QUANTITIES or role_key(k) in GRADES
    )


def typed_fields(records, keys):
    fields = []
    for k in keys:
        key = role_key(k)
        if not eligible(k):
            continue
        pattern = MEASURE if key in QUANTITIES else GRADE
        if all(isinstance(r.get(k), str) and pattern.fullmatch(r[k].strip()) for r in records):
            fields.append(k)
    return fields


MISSING = {"", "n/a", "nan", "null", "undefined"}


def missing(value):
    return value is None or isinstance(value, str) and value.strip().lower() in MISSING


def copies_label(records, key, columns):
    for role in ("answer", "rejected"):
        label = columns.get(role)
        if not label:
            continue
        labeled = [row for row in records if not missing(row.get(label))]
        if labeled and all(normalize(str(r[key])) == normalize(str(r[label])) for r in labeled):
            return True
    return False


def primary(records, keys, columns):
    fields = [
        k
        for k in typed_fields(records, keys)
        if k not in columns.values() and not copies_label(records, k, columns)
    ]
    if len(fields) < 2:
        return None
    for alias in PRIMARY:
        matches = [k for k in fields if role_key(k) == alias]
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def enrich(records, keys, columns):
    fields = []
    copies = []
    typed = typed_fields(records, keys)
    incomplete = [k for k in keys if eligible(k) and k not in typed and k not in columns.values()]
    for k in typed:
        if k in columns.values():
            continue
        # Even an innocent-looking QA grade may in fact encode the target.
        if copies_label(records, k, columns):
            copies.append(k)
        else:
            fields.append(k)
    if len(fields) > 16:
        raise Problem("Select extra_columns explicitly for this wide export.")
    return fields, copies, incomplete


def match_context(records, facts, columns, keys):
    """Join only a reviewed context field. A bad or missing key invalidates the entire join."""
    group = columns.get("group")
    if not group or any(k.lower() == "context" for k in keys):
        raise Problem("Match on one group column and keep context in the second file only.")

    def identifier(row):
        key = row.get(group)
        if (
            not isinstance(key, str)
            or key != key.strip()
            or not 1 <= len(key) <= 1000
            or key.lower() in {"n/a", "null", "undefined", "nan"}
            or re.search(r"[\r\n\t]", key)
            or CONTROL.search(key)
            or CONTACT.search(key)
            or MARKER in key
            or redact(key)[1]
        ):
            raise Problem("Use exact, non-sensitive group IDs in both exports.")
        return key

    lookup = {}
    for fact in facts:
        key = identifier(fact)
        if key in lookup:
            raise Problem("Keep one context record per group ID.")
        lookup[key] = fact.get("context")
    result = []
    for record in records:
        value = lookup.get(identifier(record))
        if (
            not isinstance(value, str)
            or not value.strip()
            or "\n" in value
            or "\r" in value
            or value.strip().lower() in {"n/a", "null", "undefined", "nan"}
            or CONTROL.search(value)
            or CONTACT.search(value)
            or MARKER in value
            or redact(value)[1]
        ):
            raise Problem("Every request needs matching, non-sensitive single-line context.")
        result.append({**record, "context": value.strip()})
    return result


def quality(rows, total):
    """Counts only. Never return customer labels or case IDs as diagnostics."""
    counts = Counter(normalize(r.answer) for r in rows)
    warnings = []
    if len(counts) == 1:
        warnings.append("single_answer")
    if 2 <= len(counts) <= 12 and max(counts.values()) >= 4 * min(counts.values()):
        warnings.append("imbalanced_answers")
    if any(normalize(r.prompt) == normalize(r.answer) for r in rows):
        warnings.append("input_matches_answer")
    return {
        "records": total,
        "retained_percent": 100 * len(rows) // total,
        "distinct_answers": len(counts),
        "largest_answer_count": max(counts.values()),
        "warnings": warnings,
    }
