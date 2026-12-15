"""Learn a column mapping for one recurring export from reviewed rows, entirely offline."""

import argparse
import hashlib
import json
from dataclasses import dataclass
from itertools import permutations
from pathlib import Path

# A workflow is supplied by the caller. Only the columns are inferred.
ARITY = {"repair": 2, "shipment": 3, "parts": 3, "inspection": 3}
RULES = {
    "repair": "A - B, continue when positive",
    "shipment": "A - B * C, ship when positive",
    "parts": "max(0, A - B - C), replenish when positive",
    "inspection": "A - B, reject above C",
}


def validate(fields):
    if not isinstance(fields, dict) or not 2 <= len(fields) <= 16:
        raise ValueError("Expected 2 to 16 quantity columns")
    for key, value in fields.items():
        if not isinstance(key, str) or not key.strip() or type(value) is not int or value < 0:
            raise ValueError("Expected named non-negative integer quantities")


@dataclass(frozen=True)
class Mapping:
    workflow: str
    schema: frozenset[str]
    columns: tuple[str, ...]

    def __post_init__(self):
        if (
            self.workflow not in ARITY
            or len(self.columns) != ARITY[self.workflow]
            or len(set(self.columns)) != len(self.columns)
            or not set(self.columns) <= self.schema
        ):
            raise ValueError("Invalid workflow or column binding")

    def _answer(self, fields):
        a = fields[self.columns[0]]
        b = fields[self.columns[1]]
        c = fields[self.columns[2]] if len(self.columns) == 3 else 0
        units = a - b
        if self.workflow == "shipment":
            units = a - b * c
        if self.workflow == "parts":
            units = max(0, a - b - c)
        return units, units > (c if self.workflow == "inspection" else 0)

    def predict(self, fields):
        validate(fields)
        if fields.keys() != self.schema:
            raise ValueError("Changed columns require a new review")
        units, decision = self._answer(fields)
        if units < 0:
            raise ValueError("Negative result requires review")
        return units, decision


def infer_mapping(workflow, examples):
    """Return one unambiguous proposal for review. Each example is (fields, units, yes)."""
    if workflow not in ARITY or len(examples) < 3:
        raise ValueError("Choose a supported workflow and provide at least three reviewed rows")
    schema = None
    for fields, units, decision in examples:
        validate(fields)
        if type(units) is not int or units < 0 or type(decision) is not bool:
            raise ValueError("Expected non-negative integer units and a boolean decision")
        if schema is None:
            schema = frozenset(fields)
        if schema != fields.keys():
            raise ValueError("All reviewed rows must use the same columns")
    if len({tuple(sorted(row.items())) for row, _, _ in examples}) < 3:
        raise ValueError("Use at least three distinct input rows")
    match = None
    for columns in permutations(sorted(schema), ARITY[workflow]):
        # Swapping the two factors or the two inventory deductions is equivalent.
        if workflow in ("shipment", "parts") and columns[1] > columns[2]:
            continue
        candidate = Mapping(workflow, schema, columns)
        if all(candidate._answer(row) == (units, decision) for row, units, decision in examples):
            if match is not None:
                raise ValueError("Ambiguous columns. Add more varied reviewed examples")
            match = candidate
    if match is None:
        raise ValueError("No mapping fits all reviewed examples")
    return match


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Repeated JSON field")
    return obj


def read_rows(raw, *, reviewed):
    result = {}
    keys = {"id", "fields"} | ({"units", "yes"} if reviewed else set())
    for i, line in enumerate(raw.splitlines(), 1):
        obj = json.loads(line, object_pairs_hook=unique_keys)
        if not isinstance(obj, dict) or obj.keys() != keys:
            raise ValueError(f"Unexpected columns on line {i}")
        key = obj["id"]
        if not isinstance(key, str) or not key.strip() or key in result:
            raise ValueError(f"Invalid or repeated record ID on line {i}")
        result[key] = obj
    if not result:
        raise ValueError("Empty input")
    return result


def propose(workflow, raw):
    rows = read_rows(raw, reviewed=True)
    mapping = infer_mapping(workflow, [(r["fields"], r["units"], r["yes"]) for r in rows.values()])
    proposal = {
        "workflow": workflow,
        "rule": RULES[workflow],
        "columns": dict(zip("ABC"[: len(mapping.columns)], mapping.columns, strict=True)),
        "ignored": sorted(mapping.schema.difference(mapping.columns)),
        "reviewed_rows": len(rows),
        "input_sha256": hashlib.sha256(raw).hexdigest(),
    }
    proposal["digest"] = hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()
    return proposal, mapping, set(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workflow", choices=ARITY)
    parser.add_argument("reviewed", type=Path)
    parser.add_argument("--apply", type=Path, help="JSONL of new records")
    parser.add_argument("--approved-digest", help="Digest from the reviewed proposal")
    args = parser.parse_args(argv)
    proposal, mapping, seen = propose(args.workflow, args.reviewed.read_bytes())
    if args.apply is None and args.approved_digest is None:
        print(json.dumps(proposal, indent=2))
        return
    if args.apply is None or proposal["digest"] != args.approved_digest:
        parser.error("Review the current mapping before supplying --apply and --approved-digest")
    rows = read_rows(args.apply.read_bytes(), reviewed=False)
    if seen.intersection(rows):
        parser.error("New inputs overlap the reviewed IDs")
    # Avoid partial output if any later row has changed names or invalid values.
    results = []
    for key, row in rows.items():
        units, decision = mapping.predict(row["fields"])
        results.append({"id": key, "units": units, "yes_no": "yes" if decision else "no"})
    for result in results:
        print(json.dumps(result))


if __name__ == "__main__":
    main()
